"""Ephemeral, throwaway PostgreSQL instance for analyzing a .sql dump file.

Hand-rolling a parser for arbitrary pg_dump output (dollar-quoted function
bodies, \\connect / \\restrict meta-commands, partitioned tables, etc.) is
brittle and easy to get subtly wrong. Instead we load the dump into a real,
disposable PostgreSQL server -- started fresh, reachable only over a Unix
socket in a private temp directory (never on the network), used purely to
let Postgres itself parse and materialize the schema -- and then introspect
it with the exact same pg_catalog queries the live-connection path uses.
The instance and every file it touches are destroyed when analysis is done.

This never executes anything against a real/production database; it only
ever talks to the scratch instance it creates and owns.
"""

from __future__ import annotations

import atexit
import shutil
import subprocess
import tempfile
from pathlib import Path

from .dsn import build_dsn


class ScratchDbError(RuntimeError):
    pass


def _find_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for pattern in Path("/usr/lib/postgresql").glob("*/bin/" + name) if Path("/usr/lib/postgresql").exists() else []:
        if pattern.is_file():
            return str(pattern)
    raise ScratchDbError(
        f"'{name}' was not found. Install a local PostgreSQL server "
        f"(e.g. `apt-get install postgresql`) to enable analyzing uploaded "
        f".sql files."
    )


class EphemeralPostgres:
    """A private, disposable PostgreSQL server for loading a dump file.

    Not thread-safe; intended for one-at-a-time interactive use (e.g. one
    per Streamlit session).
    """

    def __init__(self) -> None:
        self.data_dir = Path(tempfile.mkdtemp(prefix="pgsa_data_"))
        self.sock_dir = Path(tempfile.mkdtemp(prefix="pgsa_sock_"))
        self._started = False
        atexit.register(self.stop)

    def start(self) -> None:
        initdb = _find_binary("initdb")
        pg_ctl = _find_binary("pg_ctl")

        init = subprocess.run(
            [
                initdb,
                "-D", str(self.data_dir),
                "-U", "postgres",
                "--auth=trust",
                "--no-sync",
                "--locale=C",
                "--encoding=UTF8",
            ],
            capture_output=True,
            text=True,
        )
        if init.returncode != 0:
            raise ScratchDbError(f"initdb failed:\n{init.stderr[-4000:]}")

        start = subprocess.run(
            [
                pg_ctl,
                "-D", str(self.data_dir),
                "-w", "-t", "30",
                "-l", str(self.data_dir / "server.log"),
                "-o",
                f"-c listen_addresses='' -c unix_socket_directories='{self.sock_dir}' "
                f"-c fsync=off -c full_page_writes=off",
                "start",
            ],
            capture_output=True,
            text=True,
        )
        if start.returncode != 0:
            log = ""
            log_file = self.data_dir / "server.log"
            if log_file.exists():
                log = log_file.read_text()[-4000:]
            raise ScratchDbError(f"postgres failed to start:\n{start.stderr[-2000:]}\n{log}")

        self._started = True

    @property
    def running(self) -> bool:
        return self._started

    def dsn(self, dbname: str = "postgres") -> str:
        return build_dsn(host=str(self.sock_dir), dbname=dbname, user="postgres")

    def load_sql_file(self, path: str | Path, timeout: int = 600) -> tuple[bool, str]:
        """Load a .sql file with psql (understands \\connect / \\restrict).

        Returns (ok, stderr_tail). ok is False only if psql itself could not
        run; individual statement errors inside the dump are tolerated
        (ON_ERROR_STOP is left off, matching how a real pg_dump/psql restore
        is normally run) and surfaced in the returned text for the caller
        to show as warnings.
        """
        psql = _find_binary("psql")
        result = subprocess.run(
            [
                psql,
                "-h", str(self.sock_dir),
                "-U", "postgres",
                "-d", "postgres",
                "-q",
                "-f", str(path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return result.returncode == 0, result.stderr[-8000:]

    def list_databases(self) -> list[str]:
        import psycopg2

        conn = psycopg2.connect(self.dsn("postgres"))
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT datname FROM pg_database "
                    "WHERE NOT datistemplate AND datname <> 'postgres' "
                    "ORDER BY datname"
                )
                return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()

    def stop(self) -> None:
        if self._started:
            pg_ctl = shutil.which("pg_ctl") or None
            try:
                pg_ctl = pg_ctl or _find_binary("pg_ctl")
                subprocess.run(
                    [pg_ctl, "-D", str(self.data_dir), "-m", "fast", "-w", "stop"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except Exception:
                pass
            self._started = False
        shutil.rmtree(self.data_dir, ignore_errors=True)
        shutil.rmtree(self.sock_dir, ignore_errors=True)
