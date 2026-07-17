from parser import iter_stderr_entries

from analysis import analyze

LINES = """\
2024-01-15 02:00:00.000 UTC [1] alice@mydb ERROR:  deadlock detected
2024-01-15 02:00:05.000 UTC [2] alice@mydb ERROR:  deadlock detected
2024-01-15 02:01:00.000 UTC [3] bob@mydb LOG:  duration: 2500.0 ms  statement: SELECT * FROM big_table;
2024-01-15 02:02:00.000 UTC [4] alice@mydb LOG:  connection authorized: user=alice database=mydb
2024-01-15 02:03:00.000 UTC [5] mallory@mydb FATAL:  password authentication failed for user "mallory"
2024-01-15 02:03:10.000 UTC [6] mallory@mydb FATAL:  password authentication failed for user "mallory"
2024-01-15 02:03:20.000 UTC [7] mallory@mydb FATAL:  password authentication failed for user "mallory"
2024-01-15 02:03:30.000 UTC [8] mallory@mydb FATAL:  password authentication failed for user "mallory"
2024-01-15 02:03:40.000 UTC [9] mallory@mydb FATAL:  password authentication failed for user "mallory"
"""


def test_analyze_counts_and_findings():
    entries = list(iter_stderr_entries(LINES.splitlines(keepends=True)))
    result = analyze(entries, brute_force_threshold=5, brute_force_window_min=10)

    assert result.total_entries == 9
    assert result.deadlock_count == 2
    assert result.slow_query_count_over_threshold == 1
    assert result.slow_queries[0].duration_ms == 2500.0
    assert result.auth_failure_count == 5
    # No %h/%r in this prefix, so failures fall back to a synthetic "unknown"
    # host bucket -- repeated failures there should still be flagged.
    assert len(result.suspicious_hosts) == 1
    assert result.suspicious_hosts[0].host == "unknown"
    assert result.suspicious_hosts[0].count == 5

    severities = {f.severity for f in result.findings}
    assert "high" in severities  # brute-force + FATALs should flag high


def test_analyze_top_errors_are_normalized():
    lines = (
        '2024-01-15 02:00:00.000 UTC [1] a@d ERROR:  duplicate key value violates unique constraint "x_pkey"\n'
        '2024-01-15 02:00:01.000 UTC [2] a@d ERROR:  duplicate key value violates unique constraint "y_pkey"\n'
    )
    entries = list(iter_stderr_entries(lines.splitlines(keepends=True)))
    result = analyze(entries)
    assert len(result.top_errors) == 1
    pattern, count = result.top_errors[0]
    assert count == 2
    assert "?" in pattern
