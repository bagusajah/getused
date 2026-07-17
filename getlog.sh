#!/usr/bin/env bash
#
# getlog.sh
# Compress a log file into /tmp with a timestamped, predictable name so it
# can be downloaded/shipped for analysis. Each run has an execution id and
# writes a structured audit log.
#
# Usage:
#   ./getlog.sh [options] <filepath> [name]
#
#   <filepath>          Path to the source log file to collect.
#                         e.g. /opt/tomcat/logs/catalina.out
#   [name]              Optional base name for the output archive (no ext).
#                         Defaults to the source file's basename.
#
# Options:
#   -e, --exec-id ID    Execution id for this run (for tracing/correlation).
#                         Defaults to an auto-generated id: run-<ts>-<pid>.
#   -h, --help          Show this help.
#
# Examples:
#   ./getlog.sh /opt/tomcat/logs/catalina.out
#       -> /tmp/catalina.out-<execid>.gz
#
#   ./getlog.sh -e deploy-4213 /opt/tomcat/logs/localhost.log app-localhost
#       -> /tmp/app-localhost-deploy-4213.gz
#
# Environment overrides:
#   OUT_DIR=/var/tmp    Output directory        (default: /tmp)
#   LOG_FILE=/path.log  Audit log file          (default: <OUT_DIR>/getlog.log)
#
set -euo pipefail

OUT_DIR="${OUT_DIR:-/tmp}"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
EXEC_ID=""
POSITIONAL=()

usage() {
    sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -e|--exec-id)
            [[ $# -ge 2 ]] || { echo "[error] $1 requires a value" >&2; exit 1; }
            EXEC_ID="$2"; shift 2 ;;
        --exec-id=*)
            EXEC_ID="${1#*=}"; shift ;;
        -h|--help)
            usage ;;
        --)
            shift; while [[ $# -gt 0 ]]; do POSITIONAL+=("$1"); shift; done ;;
        -*)
            echo "[error] Unknown option: $1 (try --help)" >&2; exit 1 ;;
        *)
            POSITIONAL+=("$1"); shift ;;
    esac
done

[[ ${#POSITIONAL[@]} -ge 1 ]] || usage

SRC_PATH="${POSITIONAL[0]}"
BASE_NAME="${POSITIONAL[1]:-$(basename "${SRC_PATH}")}"

# Auto-generate an execution id if the user didn't pass one.
if [[ -z "${EXEC_ID}" ]]; then
    EXEC_ID="run-$(date +%Y%m%d-%H%M%S)-$$"
fi

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_FILE="${LOG_FILE:-${OUT_DIR}/getlog.log}"

# Ensure the log file's directory exists before we log anything.
mkdir -p "$(dirname "${LOG_FILE}")" 2>/dev/null || true

# log LEVEL MESSAGE... — writes a timestamped, exec-id-tagged line to both
# the console (stderr) and the audit log file.
log() {
    local level="$1"; shift
    local ts; ts="$(date '+%Y-%m-%d %H:%M:%S')"
    local line="${ts} [${level}] [${EXEC_ID}] $*"

    # Colorize console output by level.
    local color=""
    case "${level}" in
        INFO)  color='\033[1;34m' ;;
        WARN)  color='\033[1;33m' ;;
        ERROR) color='\033[1;31m' ;;
    esac
    printf '%b%s\033[0m\n' "${color}" "${line}" >&2

    # Plain line to the audit log (append; ignore failure so logging never
    # aborts the run).
    printf '%s\n' "${line}" >> "${LOG_FILE}" 2>/dev/null || true
}

die() { log ERROR "$*"; exit 1; }

# ---------------------------------------------------------------------------
# Validate source and destination
# ---------------------------------------------------------------------------
log INFO "getlog start: src='${SRC_PATH}' name='${BASE_NAME}' out_dir='${OUT_DIR}'"

[[ -e "${SRC_PATH}" ]] || die "Source file does not exist: ${SRC_PATH}"
[[ -f "${SRC_PATH}" ]] || die "Source is not a regular file: ${SRC_PATH}"
[[ -r "${SRC_PATH}" ]] || die "Source file is not readable: ${SRC_PATH} (try sudo)."

mkdir -p "${OUT_DIR}" || die "Cannot create output dir: ${OUT_DIR}"
[[ -w "${OUT_DIR}" ]] || die "Output dir is not writable: ${OUT_DIR}"

# ---------------------------------------------------------------------------
# Build output name and compress
# ---------------------------------------------------------------------------
OUT_FILE="${OUT_DIR}/${BASE_NAME}-${EXEC_ID}.gz"

log INFO "Compressing to ${OUT_FILE}"

# Copy through gzip so the original log is never touched/locked
# (important for active files like catalina.out).
if ! gzip -c -- "${SRC_PATH}" > "${OUT_FILE}"; then
    rm -f "${OUT_FILE}" 2>/dev/null || true
    die "Compression failed for ${SRC_PATH}"
fi

SRC_SIZE="$(du -h "${SRC_PATH}" | cut -f1)"
OUT_SIZE="$(du -h "${OUT_FILE}" | cut -f1)"

log INFO "Done: ${SRC_SIZE} -> ${OUT_SIZE} (${OUT_FILE})"

# Print the output path on stdout as the sole machine-readable result.
echo "${OUT_FILE}"
