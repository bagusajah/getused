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

# Maps a printf-style log_line_prefix escape to (named_group, inner_pattern).
# build_prefix_regex wraps the inner pattern in a named group, renaming on
# collision (e.g. "remote_host_2") so a prefix with repeated fields -- common
# with custom prefixes -- compiles instead of raising "redefinition of group".
# The first occurrence always keeps the base name, so the parser's lookups by
# "user"/"pid"/etc. still resolve to the first (primary) field of that kind.
_CODE_FIELDS = {
    "%m": ("timestamp", r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)? ?\S*"),
    "%t": ("timestamp", r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ?\S*"),
    "%n": ("timestamp", r"\d+\.\d+"),
    "%p": ("pid", r"\d+"),
    "%P": ("pid", r"\d+"),
    "%l": ("line_num", r"\d+"),
    "%u": ("user", r"[^@\[\]\s]*"),
    "%d": ("database", r"[^\s\[\]]*"),
    "%r": ("remote", r"[^\s\[\]]*"),
    "%h": ("remote_host", r"[^\s\[\]]*"),
    # %a (application_name) defaults to the literal string "[unknown]" when
    # a client hasn't set one, so its value can itself contain brackets --
    # unlike the other fields it can't be bounded by excluding "[]". Match
    # lazily instead and rely on the next literal/field in the prefix to
    # anchor where it ends.
    "%a": ("application", r".*?"),
    "%c": ("session_id", r"[0-9a-fA-F.]*"),
    "%v": ("vxid", r"\S*"),
    "%x": ("txid", r"\S*"),
    "%e": ("sqlstate", r"\w*"),
    "%i": ("command_tag", r"[^\s\[\]]*"),
}
# Non-capturing escapes.
_CODE_LITERALS = {"%q": "", "%%": "%"}

_SEVERITY_GROUP = r"(?P<severity>%s):\s*" % "|".join(sorted(ALL_SEVERITIES, key=len, reverse=True))

# Locates the leading severity keyword in a stderr line (e.g. "... user@db LOG:").
# The prefix body is whatever appears before this match. The lookbehind stops the
# keywords from matching as a substring of a longer uppercase word.
_SEVERITY_SPLIT_RE = re.compile(
    r"(?<![A-Z])(" + "|".join(sorted(ALL_SEVERITIES, key=len, reverse=True)) + r"):\s"
)

# Field recognizers used when inferring a log_line_prefix from sample lines.
# Tried in priority order at each scan position: most specific first so that,
# e.g., a "host:port" is recognised as %r before %h can grab the host half.
# The timestamp patterns deliberately exclude brackets from the optional
# trailing timezone token, so a following "[pid]" isn't swallowed into the
# timestamp span. %n/%p use a negative lookahead so the leading digits of a
# dotted IP (10.0.0.9) aren't mis-read as an epoch or pid; such tokens fall
# through to %h (or %r when a port is present).
_DETECT_FIELD_PATTERNS: list[tuple[str, "re.Pattern[str]"]] = [
    # %a (application_name): a bracketed token that isn't pure digits. Postgres
    # renders an unset application_name as "[unknown]", so the value can contain
    # brackets while a real name like "pg_dump" cannot -- emitting %a (lazy ".*?")
    # for this slot lets one template match both "[[unknown]-postgres]" and
    # "[pg_dump-postgres]" forms. Pure-digit brackets ("[12345]") stay a pid.
    ("%a", re.compile(r"\[(?![\d]+\])[^\[\]]+\]")),
    ("%m", re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+(?: [^\s\[\]]+)?")),
    ("%t", re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?: [^\s\[\]]+)?")),
    ("%n", re.compile(r"\d+\.\d+(?![.\d])")),
    ("%c", re.compile(r"[0-9a-fA-F]{8}\.[0-9a-fA-F]+")),
    ("%r", re.compile(r"[^\s\[\]():@]+[:(]\d+\)?")),
    ("%u@%d", re.compile(r"[^\s@\[\]()]+@[^\s@\[\]()]+")),
    ("%p", re.compile(r"\d+(?![.\d])")),
    ("%h", re.compile(r"[^\s@\[\]()]+")),
]


def build_prefix_regex(log_line_prefix: str) -> re.Pattern:
    """Turn a postgresql.conf log_line_prefix template into a compiled regex.

    The resulting regex has named groups for every recognised escape plus
    trailing ``severity`` and ``message`` groups. If the same escape appears
    more than once (e.g. several ``%h`` fields in a custom prefix), later
    occurrences get suffixed group names (``remote_host_2`` ...) so the regex
    still compiles; the first occurrence always keeps the base name.
    """
    pattern_parts = ["^"]
    used_names: set[str] = set()
    i = 0
    n = len(log_line_prefix)
    while i < n:
        ch = log_line_prefix[i]
        if ch == "%" and i + 1 < n:
            code = log_line_prefix[i : i + 2]
            if code in _CODE_FIELDS:
                name, inner = _CODE_FIELDS[code]
                unique = name
                suffix = 2
                while unique in used_names:
                    unique = f"{name}_{suffix}"
                    suffix += 1
                used_names.add(unique)
                pattern_parts.append(f"(?P<{unique}>{inner})")
            elif code in _CODE_LITERALS:
                pattern_parts.append(_CODE_LITERALS[code])
            else:
                # Unknown escape -- permissive non-greedy token.
                pattern_parts.append(r"\S*")
            i += 2
        else:
            pattern_parts.append(re.escape(ch))
            i += 1
    pattern_parts.append(_SEVERITY_GROUP)
    pattern_parts.append(r"(?P<message>.*)$")
    return re.compile("".join(pattern_parts), re.DOTALL)


def _tokenize_prefix_body(body: str) -> list[tuple[str, str]]:
    """Split the text preceding a severity keyword into (kind, text) tokens.

    ``kind`` is ``"L"`` for a literal run, or the escape code (``"%m"``,
    ``"%p"``, ``"%u@%d"``, ...) for a recognised field. Scanning is greedy and
    priority-ordered via ``_DETECT_FIELD_PATTERNS``; anything that no field
    matches is accumulated as a literal character.
    """
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(body)
    lit: list[str] = []
    while i < n:
        for code, pat in _DETECT_FIELD_PATTERNS:
            m = pat.match(body, i)
            if m and m.end() > i:
                if lit:
                    tokens.append(("L", "".join(lit)))
                    lit = []
                tokens.append((code, m.group(0)))
                i = m.end()
                break
        else:
            lit.append(body[i])
            i += 1
    if lit:
        tokens.append(("L", "".join(lit)))
    return tokens


@dataclass
class PrefixDetection:
    """Result of inferring a log_line_prefix from sample lines.

    ``prefix`` is the chosen template (or ``None`` if none was confident
    enough). ``candidates`` lists every template that was tried, ranked by the
    fraction of sample lines its regex matched, so a caller can show *why* a
    detection failed. Each entry is ``(template, match_fraction, votes)`` where
    ``votes`` is how many sample lines produced that skeleton.
    """
    prefix: Optional[str] = None
    candidates: list[tuple[str, float, int]] = field(default_factory=list)
    sample_count: int = 0


def _template_from_tokens(toks: list[tuple[str, str]]) -> str:
    """Render a tokenized prefix body as a log_line_prefix template string.

    A bare digit run is ambiguous between %p (pid) and %l (session line
    number); build_prefix_regex maps both to ``\\d+`` but under different group
    names, so the second+ occurrence is relabelled %l to avoid a duplicate
    "pid" group for prefixes like "%m [%p] %l ...".
    """
    parts: list[str] = []
    pid_seen = 0
    for k, v in toks:
        if k == "L":
            parts.append(v)
            continue
        if k == "%p":
            pid_seen += 1
            parts.append("%l" if pid_seen > 1 else "%p")
        else:
            parts.append(k)
    return "".join(parts)


# Accept a detected prefix only if its regex matches at least this fraction of
# the severity-bearing sample lines, and consider at most this many distinct
# skeletons (by frequency) as candidates.
_DETECT_ACCEPT_THRESHOLD = 0.5
_DETECT_MAX_CANDIDATES = 5


def detect_log_line_prefix_detailed(sample_lines: list[str]) -> PrefixDetection:
    """Infer a log_line_prefix and return a :class:`PrefixDetection`.

    Each severity-bearing sample line is tokenised into a "skeleton" (the
    sequence of field codes plus the fixed literal text). The most frequent
    skeletons become candidate templates; each candidate is scored by how many
    of *all* sample lines its compiled regex matches. Because
    :func:`build_prefix_regex` uses permissive (zero-or-more) field patterns,
    the true full prefix matches both authenticated and pre-authentication
    lines, so it wins on score even when the file head is noisy.
    """
    from collections import Counter

    bodies: list[str] = []
    full_lines: list[str] = []
    for raw in sample_lines:
        line = raw.rstrip("\r\n")
        if not line or line.startswith("\t"):
            continue
        m = _SEVERITY_SPLIT_RE.search(line)
        if not m:
            continue
        body = line[: m.start()]
        if not body.strip():
            continue
        bodies.append(body)
        full_lines.append(line)

    if not bodies:
        return PrefixDetection()

    tokenized = [_tokenize_prefix_body(b) for b in bodies]

    def skeleton(toks: list[tuple[str, str]]) -> tuple:
        # Fields collapse to just their code; literals keep their text, so two
        # lines share a skeleton iff they have identical structure AND fixed text.
        return tuple((k, v) if k == "L" else (k, "") for k, v in toks)

    skel_to_tokens: dict[tuple, list[tuple[str, str]]] = {}
    skel_counts: Counter = Counter()
    for toks in tokenized:
        skel = skeleton(toks)
        skel_to_tokens.setdefault(skel, toks)
        skel_counts[skel] += 1

    candidates: list[tuple[str, float, int]] = []
    seen_templates: set[str] = set()
    for skel, votes in skel_counts.most_common(_DETECT_MAX_CANDIDATES):
        template = _template_from_tokens(skel_to_tokens[skel])
        if template in seen_templates:
            continue
        seen_templates.add(template)
        try:
            validate_re = build_prefix_regex(template)
        except re.error:
            # Duplicate named group / otherwise invalid -- skip this candidate.
            continue
        matched = sum(1 for fl in full_lines if validate_re.match(fl))
        candidates.append((template, matched / len(full_lines), votes))

    candidates.sort(key=lambda c: c[1], reverse=True)
    prefix = candidates[0][0] if candidates and candidates[0][1] >= _DETECT_ACCEPT_THRESHOLD else None
    return PrefixDetection(prefix=prefix, candidates=candidates, sample_count=len(full_lines))


def detect_log_line_prefix(sample_lines: list[str], default: Optional[str] = None) -> Optional[str]:
    """Infer a log_line_prefix from stderr log lines; return the template or ``default``.

    Thin convenience wrapper around :func:`detect_log_line_prefix_detailed` for
    callers that only need the chosen prefix.
    """
    return detect_log_line_prefix_detailed(sample_lines).prefix or default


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
        # Prefer %r (host:port) when present -- it is the reliable host source
        # and the only one for prefixes like "%m [%p] %r ". Fall back to %h.
        # When a custom prefix repeats %h, the first occurrence is "remote_host"
        # and may be a spurious literal-like value, so %r wins whenever set.
        remote_host=_extract_host(fields.get("remote", "") or fields.get("remote_host", "") or ""),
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
            if current_fields is not None:
                yield _finalize_entry(current_fields, message_lines, source_file)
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

    if current_fields is not None:
        yield _finalize_entry(current_fields, message_lines, source_file)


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
