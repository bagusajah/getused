import csv
import gzip
import io

from parser import (
    DEFAULT_LOG_LINE_PREFIX,
    build_prefix_regex,
    detect_format,
    detect_log_line_prefix,
    detect_log_line_prefix_detailed,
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


def test_build_prefix_regex_tolerates_repeated_fields():
    # A custom prefix may repeat a field (several %h); the regex must still
    # compile, with the first occurrence keeping the base group name so the
    # parser still finds it, and later ones getting suffixed names.
    regex = build_prefix_regex("%m [%p] %h %h %r ")
    line = '2024-01-15 02:03:11.123 UTC [1] site tag 10.0.0.1(440) LOG:  hi'
    m = regex.match(line)
    assert m is not None
    assert m.group("remote_host") == "site"   # first %h keeps the base name
    assert m.group("remote_host_2") == "tag"  # second %h is suffixed
    assert m.group("pid") == "1"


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


# ---------------------------------------------------------------- detect_log_line_prefix

def test_detect_log_line_prefix_default_format():
    # The fixture uses the common "%m [%p] %u@%d " layout.
    detected = detect_log_line_prefix(STDERR_LINES.splitlines(keepends=True))
    assert detected == "%m [%p] %u@%d "


def test_detect_log_line_prefix_validates_against_samples():
    # Whatever we infer must round-trip through build_prefix_regex and match
    # every sample line we inferred it from.
    lines = STDERR_LINES.splitlines(keepends=True)
    detected = detect_log_line_prefix(lines)
    regex = build_prefix_regex(detected)
    matched = [ln for ln in lines if ln.strip() and not ln.startswith("\t") and regex.match(ln.rstrip("\r\n"))]
    assert len(matched) >= 5


def test_detect_log_line_prefix_with_remote_host():
    lines = [
        "2024-01-15 02:03:11.123 UTC [12345] alice@mydb 10.0.0.9 LOG:  connection authorized\n",
        "2024-01-15 02:03:12.456 UTC [12346] bob@mydb 10.0.0.9 LOG:  connection authorized\n",
    ]
    assert detect_log_line_prefix(lines) == "%m [%p] %u@%d %h "


def test_detect_log_line_prefix_with_remote_host_and_port():
    lines = [
        "2024-01-15 02:03:11.123 UTC [12345] alice@mydb 10.0.0.9(55221) LOG:  connection authorized\n",
        "2024-01-15 02:03:12.456 UTC [12346] bob@mydb 10.0.0.9(55222) LOG:  connection authorized\n",
    ]
    assert detect_log_line_prefix(lines) == "%m [%p] %u@%d %r "


def test_detect_log_line_prefix_without_timezone():
    # No timezone token after the timestamp -- the "[pid]" bracket must not be
    # swallowed into the inferred timestamp field.
    lines = [
        "2024-01-15 02:03:11.123 [12345] alice@mydb LOG:  duration: 1.000 ms\n",
        "2024-01-15 02:03:12.456 [12346] bob@mydb LOG:  duration: 2.000 ms\n",
    ]
    detected = detect_log_line_prefix(lines)
    assert detected == "%m [%p] %u@%d "
    # And it must actually parse the lines it was inferred from.
    entries = list(iter_stderr_entries(lines, log_line_prefix=detected))
    assert len(entries) == 2
    assert entries[0].pid == "12345"
    assert entries[0].user == "alice"


def test_detect_log_line_prefix_timestamp_without_milliseconds():
    lines = [
        "2024-01-15 02:03:11 UTC [12345] alice@mydb LOG:  hello\n",
        "2024-01-15 02:03:12 UTC [12346] bob@mydb LOG:  hello\n",
    ]
    assert detect_log_line_prefix(lines) == "%t [%p] %u@%d "


def test_detect_log_line_prefix_disambiguates_pid_and_session_line_num():
    # Two bare digit fields (pid + session line number) would both look like %p;
    # the second must be labelled %l or build_prefix_regex would emit a duplicate
    # "pid" group and reject the template.
    lines = [
        "2024-01-15 02:03:11.123 UTC [12345] 1 alice@mydb LOG:  hi\n",
        "2024-01-15 02:03:12.456 UTC [12346] 2 bob@prod ERROR:  nope\n",
    ]
    detected = detect_log_line_prefix(lines)
    assert detected == "%m [%p] %l %u@%d "
    entries = list(iter_stderr_entries(lines, log_line_prefix=detected))
    assert entries[0].pid == "12345"


def test_detect_log_line_prefix_returns_default_when_unparseable():
    # Garbage lines: no recognisable severity-prefixed structure.
    garbage = ["this is not a postgres log line\n", "neither is this one\n"]
    assert detect_log_line_prefix(garbage, default=DEFAULT_LOG_LINE_PREFIX) == DEFAULT_LOG_LINE_PREFIX
    assert detect_log_line_prefix(garbage) is None


def test_detect_log_line_prefix_ignores_continuation_and_blank_lines():
    lines = [
        "2024-01-15 02:03:11.123 UTC [12345] alice@mydb LOG:  msg\n",
        "\tcontinuation that should be ignored\n",
        "\n",
        "2024-01-15 02:03:12.456 UTC [12346] bob@mydb LOG:  msg\n",
    ]
    assert detect_log_line_prefix(lines) == "%m [%p] %u@%d "


def test_detect_log_line_prefix_end_to_end_via_parse_log_stream():
    # Detection feeds back into the real parser: inferring then parsing with
    # the inferred prefix yields the same structured fields as the known prefix.
    import io

    detected = detect_log_line_prefix(STDERR_LINES.splitlines(keepends=True))
    entries = list(parse_log_stream(io.BytesIO(STDERR_LINES.encode("utf-8")), "postgresql.log", log_line_prefix=detected))
    assert len(entries) == 5
    assert entries[0].user == "alice"
    assert entries[0].database == "mydb"
    assert entries[0].pid == "12345"
    assert entries[0].duration_ms == 15.234


def test_detect_log_line_prefix_survives_noisy_head():
    # Real log heads are messy: pre-authentication lines have empty user/db
    # (just the literal "@" left by "%u@%d"), startup lines, and continuations.
    # The full prefix must still win because its permissive regex matches all of
    # them, whereas a truncated skeleton fails to align the literals.
    lines = [
        "2024-01-15 02:00:00.000 UTC [123] @ LOG:  starting PostgreSQL 14.2\n",
        "2024-01-15 02:00:00.100 UTC [123] @ LOG:  listening on IPv4 address 0.0.0.0\n",
        "\tcontinuation that should be ignored\n",
        "2024-01-15 02:00:01.000 UTC [124] @ LOG:  connection received\n",
        "2024-01-15 02:00:02.000 UTC [125] alice@mydb LOG:  connection authorized\n",
        "2024-01-15 02:00:03.000 UTC [126] bob@mydb ERROR:  relation does not exist\n",
    ]
    detected = detect_log_line_prefix(lines)
    assert detected == "%m [%p] %u@%d "
    # And it must parse the empty-user pre-auth lines too (empty user/db).
    entries = list(iter_stderr_entries(lines, log_line_prefix=detected))
    assert len(entries) == 5
    assert entries[0].user == ""  # startup line, no user
    assert entries[3].user == "alice"


def test_detect_log_line_prefix_detailed_populates_candidates():
    lines = [
        "2024-01-15 02:03:11.123 UTC [12345] alice@mydb LOG:  x\n",
        "2024-01-15 02:03:12.456 UTC [12346] bob@mydb LOG:  y\n",
    ]
    result = detect_log_line_prefix_detailed(lines)
    assert result.prefix == "%m [%p] %u@%d "
    assert result.sample_count == 2
    assert result.candidates, "candidates should be populated"
    # ranked by match fraction descending; the winner matches everything
    top_template, top_frac, _ = result.candidates[0]
    assert top_template == "%m [%p] %u@%d "
    assert top_frac == 1.0
    assert result.candidates == sorted(result.candidates, key=lambda c: c[1], reverse=True)


def test_detect_log_line_prefix_detailed_reports_candidates_on_failure():
    # Garbage lines yield no prefix but still return a (possibly empty) candidate
    # list and a zero sample count, so the UI can explain the failure.
    result = detect_log_line_prefix_detailed(["this is not a postgres log line\n"])
    assert result.prefix is None
    assert result.sample_count == 0


def test_detect_log_line_prefix_bracketed_application_name():
    # Real-world custom prefix: "[Site] %m %d [%a-%u] [%p] %r ~~" where %a
    # (application_name) is "[unknown]" (with brackets) for some lines and
    # "pg_dump" (no brackets) for others. The %a slot must be detected as %a
    # (lazy) so ONE template matches both forms; otherwise the pg_dump line is
    # mis-parsed as a continuation and its slow query is lost.
    lines = [
        "[Evoteks] 2026-04-09 00:00:05 WIB pkugombong [[unknown]-postgres] [1803274] 192.168.5.10(56280) ~~WARNING:  there is no transaction in progress\n",
        "[Evoteks] 2026-04-09 00:00:14 WIB pkugombong [pg_dump-postgres] [1815734] 127.0.0.1(46846) ~~LOG:  duration: 6777.500 ms  statement: COPY public.t TO stdout;\n",
        "[Evoteks] 2026-04-09 00:00:30 WIB pkugombong [[unknown]-postgres] [1814997] 192.168.5.10(59666) ~~ERROR:  bad input\n",
    ]
    detected = detect_log_line_prefix(lines)
    assert detected is not None
    assert "%a" in detected, f"application slot must be %a, got {detected!r}"

    entries = list(iter_stderr_entries(lines, log_line_prefix=detected))
    # All three primary lines must become entries (the pg_dump LOG must NOT be
    # absorbed into the preceding WARNING).
    assert len(entries) == 3
    assert entries[0].severity == "WARNING"
    assert entries[1].severity == "LOG"
    assert entries[1].duration_ms == 6777.5
    assert entries[1].statement == "COPY public.t TO stdout;"
    assert entries[1].remote_host == "127.0.0.1"
    assert entries[2].severity == "ERROR"
