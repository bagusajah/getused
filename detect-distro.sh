#!/bin/sh
# detect-distro.sh - Detect the Linux distribution, version, and codename.
#
# Tries multiple sources in order of reliability:
#   1. /etc/os-release      (systemd standard, most modern distros)
#   2. lsb_release          (LSB tool, if installed)
#   3. distro-specific files (/etc/redhat-release, /etc/debian_version, ...)
#   4. uname                (last-resort fallback)
#
# Usage:
#   ./detect-distro.sh          Pretty summary
#   ./detect-distro.sh --id     Print only the distro id (e.g. ubuntu)
#   ./detect-distro.sh --json   Print machine-readable JSON

set -eu

NAME=""
ID=""
VERSION=""
CODENAME=""
SOURCE=""

detect_from_os_release() {
    for f in /etc/os-release /usr/lib/os-release; do
        if [ -r "$f" ]; then
            # shellcheck disable=SC1090
            . "$f"
            NAME="${PRETTY_NAME:-${NAME:-}}"
            ID="${ID:-}"
            VERSION="${VERSION_ID:-${VERSION:-}}"
            CODENAME="${VERSION_CODENAME:-}"
            SOURCE="$f"
            return 0
        fi
    done
    return 1
}

detect_from_lsb() {
    if command -v lsb_release >/dev/null 2>&1; then
        NAME="$(lsb_release -d -s 2>/dev/null | tr -d '"')"
        ID="$(lsb_release -i -s 2>/dev/null | tr '[:upper:]' '[:lower:]')"
        VERSION="$(lsb_release -r -s 2>/dev/null)"
        CODENAME="$(lsb_release -c -s 2>/dev/null)"
        SOURCE="lsb_release"
        return 0
    fi
    return 1
}

detect_from_files() {
    if [ -r /etc/redhat-release ]; then
        NAME="$(cat /etc/redhat-release)"
        SOURCE="/etc/redhat-release"
    elif [ -r /etc/SuSE-release ]; then
        NAME="$(head -n 1 /etc/SuSE-release)"
        SOURCE="/etc/SuSE-release"
    elif [ -r /etc/alpine-release ]; then
        NAME="Alpine Linux"
        ID="alpine"
        VERSION="$(cat /etc/alpine-release)"
        SOURCE="/etc/alpine-release"
    elif [ -r /etc/arch-release ]; then
        NAME="Arch Linux"
        ID="arch"
        SOURCE="/etc/arch-release"
    elif [ -r /etc/debian_version ]; then
        NAME="Debian GNU/Linux"
        ID="debian"
        VERSION="$(cat /etc/debian_version)"
        SOURCE="/etc/debian_version"
    else
        return 1
    fi
    return 0
}

detect_from_uname() {
    NAME="$(uname -s)"
    VERSION="$(uname -r)"
    ID="$(uname -s | tr '[:upper:]' '[:lower:]')"
    SOURCE="uname"
}

# Run detection chain.
detect_from_os_release \
    || detect_from_lsb \
    || detect_from_files \
    || detect_from_uname

# Output.
case "${1:-}" in
    --id)
        printf '%s\n' "${ID:-unknown}"
        ;;
    --json)
        printf '{"name":"%s","id":"%s","version":"%s","codename":"%s","source":"%s"}\n' \
            "$NAME" "$ID" "$VERSION" "$CODENAME" "$SOURCE"
        ;;
    -h|--help)
        sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
        ;;
    *)
        printf 'Distribution : %s\n' "${NAME:-unknown}"
        printf 'ID           : %s\n' "${ID:-unknown}"
        printf 'Version      : %s\n' "${VERSION:-unknown}"
        [ -n "$CODENAME" ] && printf 'Codename     : %s\n' "$CODENAME"
        printf 'Kernel       : %s\n' "$(uname -r)"
        printf 'Detected via : %s\n' "${SOURCE:-unknown}"
        ;;
esac
