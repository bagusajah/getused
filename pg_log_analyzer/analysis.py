"""Single-pass, memory-bounded analysis over a stream of LogEntry objects."""
from __future__ import annotations

import heapq
import itertools
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable, Optional

from normalize import normalize_message, truncate
from parser import LogEntry

DEFAULT_BUCKET_SECONDS = 60
DEFAULT_TOP_N = 20
DEFAULT_SLOW_QUERY_LIMIT = 200
DEFAULT_SLOW_QUERY_THRESHOLD_MS = 1000.0
DEFAULT_BRUTE_FORCE_THRESHOLD = 5
DEFAULT_BRUTE_FORCE_WINDOW_MIN = 10

_HOST_RE = re.compile(r"host=([^\s,]+)")
_USER_RE = re.compile(r'user "([^"]+)"')


@dataclass
class Finding:
    text: str
    severity: str  # "low" | "medium" | "high"


@dataclass
class SlowQuery:
    timestamp: Optional[datetime]
    duration_ms: float
    user: str
    database: str
    query: str
    normalized_query: str


@dataclass
class DeadlockEvent:
    timestamp: Optional[datetime]
    message: str
    context: str


@dataclass
class SuspiciousHost:
    host: str
    count: int
    users: set
    first_seen: Optional[datetime]
    last_seen: Optional[datetime]


@dataclass
class AnalysisResult:
    total_entries: int = 0
    parse_errors: int = 0
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    severity_counts: Counter = field(default_factory=Counter)
    timeline: Counter = field(default_factory=Counter)  # (bucket, severity) -> count
    bucket_seconds: int = DEFAULT_BUCKET_SECONDS

    error_message_counts: Counter = field(default_factory=Counter)  # normalized -> count
    error_message_examples: dict = field(default_factory=dict)  # normalized -> example text

    slow_queries: list = field(default_factory=list)  # heap while building, sorted list after finalize()
    slow_query_count_over_threshold: int = 0

    deadlock_count: int = 0
    deadlocks: list = field(default_factory=list)
    lock_wait_count: int = 0
    lock_waits: list = field(default_factory=list)

    connections_by_user_db: Counter = field(default_factory=Counter)
    connections_by_host: Counter = field(default_factory=Counter)
    auth_failure_count: int = 0
    auth_failures_by_host: dict = field(default_factory=dict)  # host -> list[timestamp]
    auth_failure_users_by_host: dict = field(default_factory=lambda: defaultdict(set))

    findings: list = field(default_factory=list)
    suspicious_hosts: list = field(default_factory=list)
    top_errors: list = field(default_factory=list)

    def timeline_rows(self):
        """Return sorted (bucket, severity, count) rows for charting."""
        return sorted(
            ((bucket, severity, count) for (bucket, severity), count in self.timeline.items()),
            key=lambda row: (row[0] or datetime.min, row[1]),
        )


def _bucket_for(ts: datetime, bucket_seconds: int) -> datetime:
    epoch = ts.timestamp()
    bucket_epoch = epoch - (epoch % bucket_seconds)
    return datetime.fromtimestamp(bucket_epoch, tz=ts.tzinfo)


def analyze(
    entries: Iterable[LogEntry],
    bucket_seconds: int = DEFAULT_BUCKET_SECONDS,
    top_n: int = DEFAULT_TOP_N,
    slow_query_limit: int = DEFAULT_SLOW_QUERY_LIMIT,
    slow_query_threshold_ms: float = DEFAULT_SLOW_QUERY_THRESHOLD_MS,
    brute_force_threshold: int = DEFAULT_BRUTE_FORCE_THRESHOLD,
    brute_force_window_min: int = DEFAULT_BRUTE_FORCE_WINDOW_MIN,
) -> AnalysisResult:
    result = AnalysisResult(bucket_seconds=bucket_seconds)
    slow_heap: list = []
    heap_seq = itertools.count()
    deadlock_cap = 500
    lock_wait_cap = 500
    auth_cap_per_host = 1000

    for entry in entries:
        result.total_entries += 1

        if entry.timestamp is not None:
            if result.start_time is None or entry.timestamp < result.start_time:
                result.start_time = entry.timestamp
            if result.end_time is None or entry.timestamp > result.end_time:
                result.end_time = entry.timestamp
            bucket = _bucket_for(entry.timestamp, bucket_seconds)
            result.timeline[(bucket, entry.severity)] += 1

        if entry.severity:
            result.severity_counts[entry.severity] += 1

        msg_lower = entry.message.lower()

        # --- error message grouping ---
        if entry.severity in {"ERROR", "FATAL", "PANIC", "WARNING"} and entry.message:
            key = normalize_message(entry.message)
            result.error_message_counts[key] += 1
            result.error_message_examples.setdefault(key, truncate(entry.message))

        # --- slow queries ---
        if entry.duration_ms is not None:
            if entry.duration_ms >= slow_query_threshold_ms:
                result.slow_query_count_over_threshold += 1
            query_text = entry.statement or entry.message
            sq = SlowQuery(
                timestamp=entry.timestamp,
                duration_ms=entry.duration_ms,
                user=entry.user,
                database=entry.database,
                query=truncate(query_text),
                normalized_query=normalize_message(query_text),
            )
            item = (entry.duration_ms, next(heap_seq), sq)
            if len(slow_heap) < slow_query_limit:
                heapq.heappush(slow_heap, item)
            else:
                heapq.heappushpop(slow_heap, item)

        # --- deadlocks & lock waits ---
        if "deadlock detected" in msg_lower:
            result.deadlock_count += 1
            if len(result.deadlocks) < deadlock_cap:
                result.deadlocks.append(DeadlockEvent(entry.timestamp, truncate(entry.message), truncate(entry.context)))
        elif "still waiting for" in msg_lower or "canceling statement due to lock timeout" in msg_lower or "lock timeout" in msg_lower:
            result.lock_wait_count += 1
            if len(result.lock_waits) < lock_wait_cap:
                result.lock_waits.append(DeadlockEvent(entry.timestamp, truncate(entry.message), truncate(entry.context)))

        # --- connections ---
        if "connection authorized" in msg_lower:
            result.connections_by_user_db[(entry.user, entry.database)] += 1
            host = entry.remote_host
            if host:
                result.connections_by_host[host] += 1
        elif "connection received" in msg_lower:
            host = entry.remote_host
            if not host:
                m = _HOST_RE.search(entry.message)
                host = m.group(1) if m else ""
            if host:
                result.connections_by_host[host] += 1

        # --- authentication failures ---
        if entry.severity == "FATAL" and (
            "password authentication failed" in msg_lower
            or "authentication failed" in msg_lower
            or "no pg_hba.conf entry" in msg_lower
            or "role" in msg_lower
            and "does not exist" in msg_lower
        ):
            result.auth_failure_count += 1
            host = entry.remote_host
            if not host:
                m = _HOST_RE.search(entry.message)
                host = m.group(1) if m else "unknown"
            user = entry.user
            if not user:
                m = _USER_RE.search(entry.message)
                user = m.group(1) if m else ""
            bucket_list = result.auth_failures_by_host.setdefault(host, [])
            if len(bucket_list) < auth_cap_per_host:
                bucket_list.append(entry.timestamp)
            if user:
                result.auth_failure_users_by_host[host].add(user)

    # finalize slow queries: sort descending by duration
    result.slow_queries = [sq for _, _, sq in sorted(slow_heap, key=lambda t: t[0], reverse=True)]

    _finalize_findings(result, top_n, brute_force_threshold, brute_force_window_min)
    return result


def _finalize_findings(result: AnalysisResult, top_n: int, brute_force_threshold: int, brute_force_window_min: int) -> None:
    findings = []

    # Suspicious hosts (possible brute force)
    suspicious = []
    window = timedelta(minutes=brute_force_window_min)
    for host, timestamps in result.auth_failures_by_host.items():
        ts_sorted = sorted(t for t in timestamps if t is not None)
        count = len(timestamps)
        if count < brute_force_threshold:
            continue
        flagged = count >= brute_force_threshold
        if len(ts_sorted) >= 2:
            # tighten the signal: check if `threshold` failures land within `window`
            flagged = False
            for i in range(len(ts_sorted) - brute_force_threshold + 1):
                if ts_sorted[i + brute_force_threshold - 1] - ts_sorted[i] <= window:
                    flagged = True
                    break
        if flagged:
            users = result.auth_failure_users_by_host.get(host, set())
            suspicious.append(SuspiciousHost(
                host=host,
                count=count,
                users=users,
                first_seen=ts_sorted[0] if ts_sorted else None,
                last_seen=ts_sorted[-1] if ts_sorted else None,
            ))
    result.suspicious_hosts = sorted(suspicious, key=lambda s: s.count, reverse=True)

    for s in result.suspicious_hosts:
        user_txt = f" targeting user(s) {', '.join(sorted(s.users))}" if s.users else ""
        findings.append(Finding(
            f"Possible brute-force: {s.count} failed logins from host {s.host}{user_txt} "
            f"between {s.first_seen} and {s.last_seen}.",
            "high",
        ))

    if result.deadlock_count:
        # find the busiest bucket for deadlocks to call out a time window
        dl_buckets = Counter()
        for dl in result.deadlocks:
            if dl.timestamp is not None:
                dl_buckets[_bucket_for(dl.timestamp, max(result.bucket_seconds, 3600))] += 1
        if dl_buckets:
            worst_bucket, worst_count = dl_buckets.most_common(1)[0]
            findings.append(Finding(
                f"{result.deadlock_count} deadlocks detected in total "
                f"({worst_count} of them around {worst_bucket:%H:%M}).",
                "high" if result.deadlock_count > 5 else "medium",
            ))
        else:
            findings.append(Finding(f"{result.deadlock_count} deadlocks detected.", "high" if result.deadlock_count > 5 else "medium"))

    if result.lock_wait_count:
        findings.append(Finding(
            f"{result.lock_wait_count} lock-wait/lock-timeout events detected.",
            "medium" if result.lock_wait_count > 10 else "low",
        ))

    fatal_panic = result.severity_counts.get("FATAL", 0) + result.severity_counts.get("PANIC", 0)
    if fatal_panic:
        findings.append(Finding(f"{fatal_panic} FATAL/PANIC events found — check server stability.", "high"))

    error_count = result.severity_counts.get("ERROR", 0)
    if result.total_entries and error_count / result.total_entries > 0.05:
        findings.append(Finding(
            f"High error rate: {error_count} ERROR entries "
            f"({error_count / result.total_entries:.1%} of all log lines).",
            "medium",
        ))

    if result.slow_query_count_over_threshold:
        worst = result.slow_queries[0].duration_ms if result.slow_queries else 0
        findings.append(Finding(
            f"{result.slow_query_count_over_threshold} queries exceeded the slow-query threshold "
            f"(worst: {worst:.0f} ms).",
            "high" if worst > 10000 else "medium",
        ))

    result.findings = sorted(findings, key=lambda f: {"high": 0, "medium": 1, "low": 2}[f.severity])

    result.top_errors = result.error_message_counts.most_common(top_n)
