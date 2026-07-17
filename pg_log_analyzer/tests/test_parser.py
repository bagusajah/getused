import csv
import gzip
import io

from parser import (
    DEFAULT_LOG_LINE_PREFIX,
    build_prefix_regex,
    detect_format,
    iter_csvlog_entries,
    iter_stderr_entries,
    parse_log_stream,
)

STDERR_LINES = """\
2024-01-15 02:03:11.123 UTC [12345] alice@mydb LOG:  duration: 15.234 ms  statement: SELECT * FROM users WHERE id = 1;
2024-01-15 02:03:12.456 UTC [12346] bob@mydb ERROR:  duplicate key value violates unique constraint "users_pkey"
2024-01-15 02:03:12.456 UTC [12346] bob@mydb DETAIL:  Key (id)=(5) already exists.
2024-01-15 02:03:12.456 UTC [12346] bob@mydb STATEMENT:  INSERT INTO users (id, name) VALUES (5, 'carol');
2024-01-15 02:04:00.000 UTC [12350] alice@mydb ERROR:  deadlock detected
2024-01-15 02:04:00.000 UTC [12350] alice@mydb DETAIL:  Process 123 waits for ShareLock on transaction 456; blocked by process 789.
2024-01-15 02:04:00.000 UTC [12350] alice@mydb CONTEXT:  while updating tuple (0,1) in relation "accounts"
2011-12-14 22:14:02 EST [42353] postgres@postgres FATAL:  password authentication failed for user "postgres"
2011-12-14 22:14:05 EST [42354] postgres@postgres FATAL:  password authentication failed for user "postgres"
"""


def test_build_prefix_regex_matches_default_prefix():
    regex = build_prefix_regex(DEFAULT_LOG_LINE_PREFIX)
    line = '2024-01-15 02:03:11.123 UTC [12345] alice@mydb LOG:  duration: 15.234 ms  statement: SELECT 1;'
    m = regex.match(line)
    assert m is not None
    assert m.group("pid") == "12345"
    assert m.group("user") == "alice"
    assert m.group("database") == "mydb"
    assert m.group("severity") == "LOG"


def test_iter_stderr_entries_basic_fields():
    entries = list(iter_stderr_entries(STDERR_LINES.splitlines(keepends=True)))
    # 4 primary entries: LOG(duration), ERROR(duplicate key), ERROR(deadlock), FATAL, FATAL
    assert len(entries) == 5

    first = entries[0]
    assert first.severity == "LOG"
    assert first.pid == "12345"
    assert first.user == "alice"
    assert first.database == "mydb"
    assert first.duration_ms == 15.234
    assert first.statement == "SELECT * FROM users WHERE id = 1;"


def test_iter_stderr_entries_attaches_detail_and_statement():
    entries = list(iter_stderr_entries(STDERR_LINES.splitlines(keepends=True)))
    dup_key = entries[1]
    assert dup_key.severity == "ERROR"
    assert "duplicate key" in dup_key.message
    assert "already exists" in dup_key.detail
    assert "INSERT INTO users" in dup_key.statement


def test_iter_stderr_entries_deadlock_with_context():
    entries = list(iter_stderr_entries(STDERR_LINES.splitlines(keepends=True)))
    deadlock = entries[2]
    assert "deadlock detected" in deadlock.message
    assert "ShareLock" in deadlock.detail
    assert "accounts" in deadlock.context


def test_iter_stderr_entries_auth_failures():
    entries = list(iter_stderr_entries(STDERR_LINES.splitlines(keepends=True)))
    auth_failures = [e for e in entries if e.severity == "FATAL"]
    assert len(auth_failures) == 2
    assert "password authentication failed" in auth_failures[0].message


def test_detect_format_stderr():
    assert detect_format("postgresql.log", STDERR_LINES.splitlines(keepends=True)) == "stderr"


def _build_csv_row(**overrides):
    columns = [
        "timestamp", "user", "database", "pid", "remote", "session_id",
        "session_line_num", "command_tag", "session_start_time", "vxid", "txid",
        "severity", "sqlstate", "message", "detail", "hint", "internal_query",
        "internal_query_pos", "context", "statement", "query_pos", "location",
        "application", "backend_type", "leader_pid", "query_id",
    ]
    defaults = {c: "" for c in columns}
    defaults.update({
        "timestamp": "2024-01-15 02:03:11.123 UTC",
        "user": "alice",
        "database": "mydb",
        "pid": "12345",
        "remote": "127.0.0.1:54321",
        "severity": "LOG",
        "sqlstate": "00000",
        "message": "duration: 15.234 ms  statement: SELECT * FROM users WHERE id = 1;",
        "backend_type": "client backend",
    })
    defaults.update(overrides)
    return [defaults[c] for c in columns]


def _csv_text(rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def test_detect_format_csv():
    text = _csv_text([_build_csv_row()])
    assert detect_format("postgresql.csv", text.splitlines(keepends=True)) == "csv"


def test_iter_csvlog_entries_basic_fields():
    text = _csv_text([_build_csv_row()])
    entries = list(iter_csvlog_entries(io.StringIO(text)))
    assert len(entries) == 1
    e = entries[0]
    assert e.severity == "LOG"
    assert e.user == "alice"
    assert e.database == "mydb"
    assert e.pid == "12345"
    assert e.remote_host == "127.0.0.1"
    assert e.duration_ms == 15.234
    assert e.statement == "SELECT * FROM users WHERE id = 1;"


def test_iter_csvlog_entries_deadlock_and_auth_failure():
    rows = [
        _build_csv_row(severity="ERROR", sqlstate="40P01", message="deadlock detected", context="while updating tuple"),
        _build_csv_row(
            severity="FATAL",
            sqlstate="28P01",
            user="",
            message='password authentication failed for user "admin"',
            remote="10.0.0.5:5432",
        ),
    ]
    text = _csv_text(rows)
    entries = list(iter_csvlog_entries(io.StringIO(text)))
    assert entries[0].severity == "ERROR"
    assert "deadlock detected" in entries[0].message
    assert entries[1].severity == "FATAL"
    assert entries[1].remote_host == "10.0.0.5"


def test_iter_csvlog_entries_handles_embedded_newlines_in_query():
    row = _build_csv_row(message="duration: 5.0 ms  statement: SELECT *\nFROM users;")
    text = _csv_text([row])
    entries = list(iter_csvlog_entries(io.StringIO(text)))
    assert len(entries) == 1
    assert "FROM users" in entries[0].statement


def test_parse_log_stream_autodetects_and_decompresses_gzip():
    raw = gzip.compress(STDERR_LINES.encode("utf-8"))
    entries = list(parse_log_stream(io.BytesIO(raw), "postgresql.log.gz"))
    assert len(entries) == 5
    assert entries[0].severity == "LOG"


def test_parse_log_stream_custom_prefix_with_remote_host():
    prefix = "%m [%p] %u@%d %h "
    line = '2024-01-15 02:03:11.123 UTC [12345] alice@mydb 10.0.0.9 LOG:  connection authorized: user=alice database=mydb\n'
    entries = list(iter_stderr_entries([line], log_line_prefix=prefix))
    assert len(entries) == 1
    assert entries[0].remote_host == "10.0.0.9"


def test_prefix_with_bracketed_application_and_r_host_port():
    # Real-world prefix seen in production: "[Site] %m %d [%a-%u] [%p] %r ~~"
    # %a defaults to the literal "[unknown]" (brackets and all) when a
    # client hasn't set application_name, and %r bundles host+port together.
    prefix = "[Site] %m %d [%a-%u] [%p] %r ~~"
    line = (
        "[Site] 2026-04-09 00:00:30 WIB mydb [[unknown]-postgres] [1814997] "
        '192.168.5.10(59666) ~~ERROR:  invalid input syntax for type smallint: "" at character 1247\n'
    )
    entries = list(iter_stderr_entries([line], log_line_prefix=prefix))
    assert len(entries) == 1
    e = entries[0]
    assert e.application == "[unknown]"
    assert e.user == "postgres"
    assert e.database == "mydb"
    assert e.remote_host == "192.168.5.10"


def test_multiline_statement_continuation_does_not_leak_into_message():
    # Regression test: continuation (tab-indented) lines after a STATEMENT
    # must attach to the statement field, not bleed into the ERROR message
    # of the primary entry that preceded it.
    lines = [
        '2024-01-15 02:00:00.000 UTC [1] a@d ERROR:  syntax error at or near "AND" at character 42\n',
        "2024-01-15 02:00:00.000 UTC [1] a@d STATEMENT:  SELECT * FROM foo\n",
        "\tinner join bar on bar.id = foo.id\n",
        "\tWHERE 1=1 AND\n",
    ]
    entries = list(iter_stderr_entries(lines))
    assert len(entries) == 1
    e = entries[0]
    assert e.message == 'syntax error at or near "AND" at character 42'
    assert "inner join bar" in e.statement
    assert "WHERE 1=1 AND" in e.statement
    assert "inner join" not in e.message
