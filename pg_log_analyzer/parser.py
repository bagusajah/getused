"""Streaming parser for PostgreSQL log files (stderr and csvlog formats).

Both parsing entry points are generators: entries are produced one at a time
from an iterable of lines / a file-like object, so callers can process
arbitrarily large files without holding the whole file (or the whole list of
parsed entries) in memory.
"""
from __future__ import annotations

import csv
import gzip
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import IO, Iterable, Iterator, Optional

try:
    from dateutil import parser as dateutil_parser
except ImportError:  # pragma: no cover - dateutil is a required dependency
    dateutil_parser = None

DEFAULT_LOG_LINE_PREFIX = "%m [%p] %u@%d "

PRIMARY_SEVERITIES = {
    "LOG", "ERROR", "FATAL", "PANIC", "WARNING", "NOTICE", "INFO",
    "DEBUG1", "DEBUG2", "DEBUG3", "DEBUG4", "DEBUG5",
}
SECONDARY_SEVERITIES = {"DETAIL", "HINT", "STATEMENT", "CONTEXT", "QUERY"}
ALL_SEVERITIES = PRIMARY_SEVERITIES | SECONDARY_SEVERITIES

# Maps a printf-style log_line_prefix escape to a named regex group.
# Unknown escapes fall back to a permissive non-greedy token.
_CODE_PATTERNS = {
    "%m": r"(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)? ?\S*)",
    "%t": r"(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ?\S*)",
    "%n": r"(?P<timestamp>\d+\.\d+)",
    "%p": r"(?P<pid>\d+)",
    "%P": r"(?P<pid>\d+)",
    "%l": r"(?P<line_num>\d+)",
    "%u": r"(?P<user>[^@\[\]\s]*)",
    "%d": r"(?P<database>[^\s\[\]]*)",
    "%r": r"(?P<remote>[^\s\[\]]*)",
    "%h": r"(?P<remote_host>[^\s\[\]]*)",
    # %a (application_name) defaults to the literal string "[unknown]" when
    # a client hasn't set one, so its value can itself contain brackets --
    # unlike the other fields it can't be bounded by excluding "[]". Match
    # lazily instead and rely on the next literal/field in the prefix to
    # anchor where it ends.
    "%a": r"(?P<application>.*?)",
    "%c": r"(?P<session_id>[0-9a-fA-F.]*)",
    "%v": r"(?P<vxid>\S*)",
    "%x": r"(?P<txid>\S*)",
    "%e": r"(?P<sqlstate>\w*)",
    "%i": r"(?P<command_tag>[^\s\[\]]*)",
    "%q": "",
    "%%": "%",
}

_SEVERITY_GROUP = r"(?P<severity>%s):\s*" % "|".join(sorted(ALL_SEVERITIES, key=len, reverse=True))


def build_prefix_regex(log_line_prefix: str) -> re.Pattern:
    """Turn a postgresql.conf log_line_prefix template into a compiled regex.

    The resulting regex has named groups for every recognised escape plus
    trailing ``severity`` and ``message`` groups.
    """
    pattern_parts = ["^"]
    i = 0
    n = len(log_line_prefix)
    while i < n:
        ch = log_line_prefix[i]
        if ch == "%" and i + 1 < n:
            code = log_line_prefix[i : i + 2]
            pattern_parts.append(_CODE_PATTERNS.get(code, r"\S*"))
            i += 2
        else:
            pattern_parts.append(re.escape(ch))
            i += 1
    pattern_parts.append(_SEVERITY_GROUP)
    pattern_parts.append(r"(?P<message>.*)$")
    return re.compile("".join(pattern_parts), re.DOTALL)


_DURATION_RE = re.compile(
    r"duration:\s*([\d.]+)\s*ms(?:\s+(?:statement|execute\s+\S+):\s*(.*))?",
    re.IGNORECASE | re.DOTALL,
)

_CSV_COLUMNS = [
    "timestamp", "user", "database", "pid", "remote", "session_id",
    "session_line_num", "command_tag", "session_start_time", "vxid", "txid",
    "severity", "sqlstate", "message", "detail", "hint", "internal_query",
    "internal_query_pos", "context", "statement", "query_pos", "location",
    "application", "backend_type", "leader_pid", "query_id",
]


@dataclass
class LogEntry:
    timestamp: Optional[datetime] = None
    pid: str = ""
    user: str = ""
    database: str = ""
    severity: str = ""
    sqlstate: str = ""
    message: str = ""
    detail: str = ""
    hint: str = ""
    statement: str = ""
    context: str = ""
    application: str = ""
    remote_host: str = ""
    duration_ms: Optional[float] = None
    source_file: str = ""
    parse_error: bool = False
    raw: str = field(default="", repr=False)


def _parse_timestamp(text: str) -> Optional[datetime]:
    if not text:
        return None
    text = text.strip()
    if dateutil_parser is not None:
        try:
            return dateutil_parser.parse(text)
        except (ValueError, OverflowError):
            return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f %Z", "%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


_HOST_PORT_RE = re.compile(r"^([^\s(:]+)(?:[:(]\d+\)?)?$")


def _extract_host(value: str) -> str:
    """Strip a trailing port from a %r-style 'host(port)' or 'host:port' value."""
    if not value:
        return ""
    m = _HOST_PORT_RE.match(value)
    return m.group(1) if m else value


def _apply_duration(message: str) -> tuple[Optional[float], Optional[str]]:
    m = _DURATION_RE.search(message or "")
    if not m:
        return None, None
    duration = float(m.group(1))
    statement = m.group(2).strip() if m.group(2) else None
    return duration, statement


def _finalize_entry(fields: dict, message_lines: list[str], source_file: str) -> LogEntry:
    message = "\n".join(line for line in message_lines if line is not None)
    entry = LogEntry(
        timestamp=_parse_timestamp(fields.get("timestamp", "")),
        pid=fields.get("pid", "") or "",
        user=fields.get("user", "") or "",
        database=fields.get("database", "") or "",
        severity=fields.get("severity", "") or "",
        sqlstate=fields.get("sqlstate", "") or "",
        message=message,
        detail=fields.get("detail", "") or "",
        hint=fields.get("hint", "") or "",
        statement=fields.get("statement", "") or "",
        context=fields.get("context", "") or "",
        application=fields.get("application", "") or "",
        remote_host=_extract_host(fields.get("remote_host", "") or fields.get("remote", "") or ""),
        source_file=source_file,
    )
    duration, inline_statement = _apply_duration(entry.message)
    entry.duration_ms = duration
    if inline_statement and not entry.statement:
        entry.statement = inline_statement
    return entry


def iter_stderr_entries(lines: Iterable[str], log_line_prefix: str = DEFAULT_LOG_LINE_PREFIX, source_file: str = "") -> Iterator[LogEntry]:
    """Parse plain-text (stderr format) PostgreSQL log lines into LogEntry objects."""
    prefix_re = build_prefix_regex(log_line_prefix)

    current_fields: Optional[dict] = None
    message_lines: list[str] = []
    # Points at whichever field continuation (tab-indented) lines should be
    # appended to: "message" for the primary line, or a key into
    # current_fields for a secondary line (DETAIL/HINT/STATEMENT/CONTEXT).
    active_field: str = "message"
    unparsed_buffer: list[str] = []

    def flush():
        nonlocal current_fields, message_lines
        if current_fields is not None:
            yield _finalize_entry(current_fields, message_lines, source_file)
        current_fields = None
        message_lines = []

    def append_continuation(text: str) -> None:
        if current_fields is None:
            return
        if active_field == "message":
            message_lines.append(text)
        else:
            existing = current_fields.get(active_field, "")
            current_fields[active_field] = (existing + "\n" + text) if existing else text

    for raw_line in lines:
        line = raw_line.rstrip("\n").rstrip("\r")
        if not line:
            continue
        if line.startswith("\t"):
            # Continuation of whichever field was most recently opened.
            append_continuation(line[1:])
            continue

        m = prefix_re.match(line)
        if m is None:
            # Doesn't match our prefix at all -- either garbage, or a
            # continuation line that (unusually) wasn't tab-prefixed.
            if current_fields is not None:
                append_continuation(line)
            else:
                unparsed_buffer.append(line)
            continue

        severity = m.group("severity")
        msg = m.group("message")

        if severity in PRIMARY_SEVERITIES:
            yield from flush()
            current_fields = m.groupdict()
            message_lines = [msg]
            active_field = "message"
        elif severity in SECONDARY_SEVERITIES:
            if current_fields is None:
                continue
            key = severity.lower()
            if key == "query":
                key = "statement"
            existing = current_fields.get(key, "")
            current_fields[key] = (existing + "\n" + msg) if existing else msg
            active_field = key
        else:  # pragma: no cover - defensive, severity group is a closed set
            append_continuation(line)

    yield from flush()


def iter_csvlog_entries(fileobj: Iterable[str], source_file: str = "") -> Iterator[LogEntry]:
    """Parse csvlog-format PostgreSQL log lines into LogEntry objects.

    csvlog fields can contain embedded newlines, so this must operate on a
    real file-like object (or list of lines) via csv.reader, not on
    pre-split lines.
    """
    reader = csv.reader(fileobj)
    for row in reader:
        if not row:
            continue
        values = dict(zip(_CSV_COLUMNS, row))
        entry = LogEntry(
            timestamp=_parse_timestamp(values.get("timestamp", "")),
            pid=values.get("pid", "") or "",
            user=values.get("user", "") or "",
            database=values.get("database", "") or "",
            severity=(values.get("severity", "") or "").upper(),
            sqlstate=values.get("sqlstate", "") or "",
            message=values.get("message", "") or "",
            detail=values.get("detail", "") or "",
            hint=values.get("hint", "") or "",
            statement=values.get("statement", "") or "",
            context=values.get("context", "") or "",
            application=values.get("application", "") or "",
            remote_host=_extract_host(values.get("remote", "") or ""),
            source_file=source_file,
        )
        duration, inline_statement = _apply_duration(entry.message)
        entry.duration_ms = duration
        if inline_statement and not entry.statement:
            entry.statement = inline_statement
        yield entry


def detect_format(filename: str, sample_lines: list[str]) -> str:
    """Return 'csv' or 'stderr' based on filename hint and content sniffing."""
    lower = filename.lower()
    if lower.endswith(".csv") or lower.endswith(".csv.gz"):
        return "csv"
    if lower.endswith(".log") or lower.endswith(".log.gz") or lower.endswith(".txt"):
        pass  # fall through to sniffing, extension alone isn't conclusive enough

    for line in sample_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith('"'):
            try:
                row = next(csv.reader([stripped]))
            except (csv.Error, StopIteration):
                return "stderr"
            if len(row) >= 13:
                return "csv"
        return "stderr"
    return "stderr"


def open_text_stream(fileobj: IO[bytes], filename: str) -> IO[str]:
    """Wrap a binary file-like object, transparently decompressing .gz files."""
    is_gzip = filename.lower().endswith(".gz")
    if hasattr(fileobj, "seek"):
        try:
            fileobj.seek(0)
        except (OSError, io.UnsupportedOperation):
            pass
    if is_gzip:
        return io.TextIOWrapper(gzip.GzipFile(fileobj=fileobj), encoding="utf-8", errors="replace")
    return io.TextIOWrapper(fileobj, encoding="utf-8", errors="replace")


def parse_log_stream(
    fileobj: IO[bytes],
    filename: str,
    log_line_prefix: str = DEFAULT_LOG_LINE_PREFIX,
) -> Iterator[LogEntry]:
    """Auto-detect format and parse a single uploaded log file, streaming entries."""
    text_stream = open_text_stream(fileobj, filename)

    # Peek a few lines to sniff the format, then re-wrap so parsing still
    # streams from the start without buffering the whole file.
    sample: list[str] = []
    for _ in range(5):
        line = text_stream.readline()
        if not line:
            break
        sample.append(line)

    fmt = detect_format(filename, sample)

    def rechained() -> Iterator[str]:
        for line in sample:
            yield line
        yield from text_stream

    if fmt == "csv":
        yield from iter_csvlog_entries(rechained(), source_file=filename)
    else:
        yield from iter_stderr_entries(rechained(), log_line_prefix=log_line_prefix, source_file=filename)
