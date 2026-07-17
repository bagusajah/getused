#!/usr/bin/env bash
#
# getlog.sh
# Compress a log file into /tmp with a timestamped, predictable name so it
# can be downloaded/shipped for analysis.
#
# Usage:
#   ./getlog.sh <filepath> [name]
#
#   <filepath>   Path to the source log file to collect.
#                  e.g. /opt/tomcat/logs/catalina.out
#   [name]       Optional base name for the output archive (no extension).
#                  Defaults to the source file's basename.
#
# Examples:
#   ./getlog.sh /opt/tomcat/logs/catalina.out
#       -> /tmp/catalina.out-20260622-101530.gz
#
#   ./getlog.sh /opt/tomcat/logs/localhost.log app-localhost
#       -> /tmp/app-localhost-20260622-101530.gz
#
# Output dir can be overridden:  OUT_DIR=/var/tmp ./getlog.sh <filepath>
#
set -euo pipefail

OUT_DIR="${OUT_DIR:-/tmp}"

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
}

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------
[[ $# -ge 1 ]] || usage
case "${1:-}" in -h|--help) usage ;; esac

SRC_PATH="$1"
BASE_NAME="${2:-$(basename "${SRC_PATH}")}"

# ---------------------------------------------------------------------------
# Validate source
# ---------------------------------------------------------------------------
[[ -e "${SRC_PATH}" ]] || die "Source file does not exist: ${SRC_PATH}"
[[ -f "${SRC_PATH}" ]] || die "Source is not a regular file: ${SRC_PATH}"
[[ -r "${SRC_PATH}" ]] || die "Source file is not readable: ${SRC_PATH} (try sudo)."

mkdir -p "${OUT_DIR}" || die "Cannot create output dir: ${OUT_DIR}"
[[ -w "${OUT_DIR}" ]] || die "Output dir is not writable: ${OUT_DIR}"

# ---------------------------------------------------------------------------
# Build output name and compress
# ---------------------------------------------------------------------------
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
OUT_FILE="${OUT_DIR}/${BASE_NAME}-${TIMESTAMP}.gz"

log "Source : ${SRC_PATH}"
log "Output : ${OUT_FILE}"

# Copy through gzip so the original log is never touched/locked
# (important for active files like catalina.out).
gzip -c -- "${SRC_PATH}" > "${OUT_FILE}" \
    || die "Compression failed."

SRC_SIZE="$(du -h "${SRC_PATH}" | cut -f1)"
OUT_SIZE="$(du -h "${OUT_FILE}" | cut -f1)"

log "Done.  ${SRC_SIZE} -> ${OUT_SIZE}"
echo "${OUT_FILE}"
