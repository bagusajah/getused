# pg_schema_analyzer -- Streamlit dashboard
#
# Bundles a local PostgreSQL server binary (initdb/pg_ctl/postgres) in
# addition to the psql client. It's never used to serve traffic -- the app
# only shells out to it to spin up a private, Unix-socket-only, throwaway
# instance for the "upload a .sql dump" feature (see
# pg_schema_analyzer/scratch_db.py). That instance never listens on the
# network and is destroyed after each analysis.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/usr/local/pgbin:${PATH}"

RUN apt-get update && \
    apt-get install -y --no-install-recommends postgresql locales tini && \
    rm -rf /var/lib/apt/lists/* && \
    # en_US.UTF-8 is the locale most pg_dump files declare for their
    # databases; without it, loading an uploaded dump's CREATE DATABASE
    # statements fails. Uploads that use a different server locale may
    # still fail to load -- see README.
    sed -i 's/# en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen && \
    locale-gen && \
    # initdb/pg_ctl/postgres live under a version-specific path on Debian;
    # symlink them somewhere version-independent and stable.
    PG_BIN="$(find /usr/lib/postgresql -maxdepth 2 -type d -name bin | sort -V | tail -1)" && \
    mkdir -p /usr/local/pgbin && \
    ln -s "$PG_BIN"/initdb /usr/local/pgbin/initdb && \
    ln -s "$PG_BIN"/pg_ctl /usr/local/pgbin/pg_ctl && \
    ln -s "$PG_BIN"/postgres /usr/local/pgbin/postgres

ENV LANG=en_US.UTF-8 \
    LC_ALL=en_US.UTF-8 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pg_schema_analyzer ./pg_schema_analyzer
COPY streamlit_app.py .

RUN useradd --create-home --uid 1000 appuser && \
    chown -R appuser:appuser /app
USER appuser

# Cloud Run (and similar PaaS targets) inject PORT at runtime and require
# the container to listen on *that* port, not a fixed one -- default to
# 8080 (Cloud Run's own default) for parity when running locally without
# PORT set. This needs a shell to expand $PORT, so tini is PID 1 (proper
# signal forwarding + zombie reaping for the postgres child processes the
# scratch-instance feature spawns) and `exec` hands off to streamlit so it
# -- not the shell -- receives SIGTERM directly on scale-down/redeploy.
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD sh -c 'python -c "import urllib.request; urllib.request.urlopen(\"http://localhost:${PORT:-8080}/_stcore/health\")"' || exit 1

ENTRYPOINT ["tini", "--"]
CMD ["sh", "-c", "exec streamlit run streamlit_app.py --server.port=${PORT:-8080} --server.address=0.0.0.0"]
