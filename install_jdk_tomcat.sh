#!/usr/bin/env bash
#
# install_jdk_tomcat.sh
# Automated JDK 17 + Apache Tomcat 10.1.50 installation for a fresh Linux VM,
# with optional creation of the ORM project directory structure.
#
# Supports two families (auto-detected):
#   - RHEL / Fedora / Rocky / Alma / CentOS Stream   (dnf / yum)
#   - Debian / Ubuntu                                (apt)
#
# PIPELINE MODES  (cumulative — each step includes the previous ones):
#   sudo ./install_jdk_tomcat.sh                   # update + java + tomcat  [default]
#   sudo ./install_jdk_tomcat.sh --update          # system update only
#   sudo ./install_jdk_tomcat.sh --java            # update + java
#   sudo ./install_jdk_tomcat.sh --with-dirs       # update + java + tomcat + project dirs
#
# SINGLE-TASK MODES  (run exactly one step, skipping all others):
#   sudo ./install_jdk_tomcat.sh --only-update     # only: system update
#   sudo ./install_jdk_tomcat.sh --only-java       # only: java install
#   sudo ./install_jdk_tomcat.sh --only-tomcat     # only: tomcat install
#   sudo ./install_jdk_tomcat.sh --only-dirs       # only: create project dirs
#
# ENV OVERRIDES (non-interactive equivalents):
#   TOMCAT_VERSION=10.1.51 sudo -E ./install_jdk_tomcat.sh
#
set -euo pipefail

# ---------------------------------------------------------------------------
# Configuration (override via environment if needed)
# ---------------------------------------------------------------------------
TOMCAT_VERSION="${TOMCAT_VERSION:-10.1.50}"
TOMCAT_MAJOR="${TOMCAT_VERSION%%.*}"
CATALINA_HOME="/opt/tomcat"
TOMCAT_USER="tomcat"
TOMCAT_UID="${TOMCAT_UID:-}"        # set to match the NFS file owner UID if needed
TOMCAT_TARBALL="apache-tomcat-${TOMCAT_VERSION}.tar.gz"
TOMCAT_URL_LIVE="https://downloads.apache.org/tomcat/tomcat-${TOMCAT_MAJOR}/v${TOMCAT_VERSION}/bin/${TOMCAT_TARBALL}"
TOMCAT_URL_ARCHIVE="https://archive.apache.org/dist/tomcat/tomcat-${TOMCAT_MAJOR}/v${TOMCAT_VERSION}/bin/${TOMCAT_TARBALL}"
JVM_OPTS_MEM="-Xms512M -Xmx1024M"

# Local paths for state files that must NOT live on NFS.
# PID file and per-instance work dir on NFS cause lock/start-stop failures.
TOMCAT_LOCAL_HOME="/var/lib/tomcat"         # local home for the tomcat user
TOMCAT_PID_DIR="/run/tomcat"                # tmpfs — recreated on every boot
TOMCAT_PID_FILE="${TOMCAT_PID_DIR}/tomcat.pid"

ASSETS_DIR="${CATALINA_HOME}/project-assets"
LOGS_DIR="${CATALINA_HOME}/project-logs"

# Flag: skip chown/chmod on CATALINA_HOME when it is an NFS mount.
# Auto-detected below; can be overridden: NFS_MOUNT=yes|no
NFS_MOUNT="${NFS_MOUNT:-}"

PROJECT_ASSET_DIRS=(
    ACTION_PLAN
    ACTION_PLAN_LED
    AE_RCTS_WORKING_PAPER
    ANNUAL_PLAN
    ARBUTUS_EXE_FILE
    ARBUTUS_FOLDER
    ASST_SIMPLE
    AUDIT_OPINION
    AUDIT_SKAIT
    AVATAR_PROFILE
    CAPITAL_REQ_RESULT
    CAPITAL_REQ_SOURCE
    CAPITAL_REQ_TEMPLATE
    CREDIT_MONITORING_CREDIT_ACQUISITION
    CREDIT_MONITORING_TMT_PENSIUN
    CRO
    DATABASE_LAPORAN_HASIL_PEMERIKSAAN
    DP_CASH_OPNAME
    DS_SHARED
    DS_SHARED_BCKUP
    ELIB
    FILE_MASTER
    FRAUD
    GAP_SATKER
    GPT_DOCUMENT_KNOWLEDGE
    KPI_CORPORATE_OBJECTIVE
    KRI
    LAPORAN_HASIL_PEMERIKSAAN
    LAPORAN_KLARIFIKASI_KEGIATAN
    LEGAL_SACTIONS
    OTHER_SOURCE
    OUTPUT_REPORT_ARBUTUS_FOLDER
    POLICY
    RCMI
    RCSA_ASST
    REGULATORY_HANDLING
    REPORT_MONITORING
    RISK_OWNER_ACTUAL
    RISK_OWNER_INHERENT
    RISK_OWNER_TARGET
    RISK_PROFILE_MANUAL
    RISK_TYPE_VS_DEPARTMENT_WEIGHTAGE
    RLED
    RMI
    SAF
    SAF_OJK_RESULT
    SAF_OJK_TEMPLATE
    SAF_REPORT_TEMPLATE
    SOCIALIZATION_METHOD
    TEMPLATE_OJK
    TRESHOLD_BOTTOM_UP
    USER_GUIDE
    attachment/topDown
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
log()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    grep '^#' "$0" | sed -n '3,36p' | sed 's/^# \{0,1\}//'
    exit 0
}

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
# Task flags — default is the full pipeline without dirs.
DO_UPDATE=yes
DO_JAVA=yes
DO_TOMCAT=yes
DO_DIRS=no

# Track whether the user explicitly set a mode (to enable the interactive
# dirs prompt only when no explicit mode was given).
EXPLICIT_MODE=no

parse_args() {
    for arg in "$@"; do
        case "$arg" in
            # ── Pipeline modes (cumulative) ──────────────────────────────
            --update)
                DO_UPDATE=yes; DO_JAVA=no; DO_TOMCAT=no; DO_DIRS=no
                EXPLICIT_MODE=yes ;;
            --java)
                DO_UPDATE=yes; DO_JAVA=yes; DO_TOMCAT=no; DO_DIRS=no
                EXPLICIT_MODE=yes ;;
            --with-dirs)
                DO_UPDATE=yes; DO_JAVA=yes; DO_TOMCAT=yes; DO_DIRS=yes
                EXPLICIT_MODE=yes ;;

            # ── Single-task modes ────────────────────────────────────────
            --only-update)
                DO_UPDATE=yes; DO_JAVA=no; DO_TOMCAT=no; DO_DIRS=no
                EXPLICIT_MODE=yes ;;
            --only-java)
                DO_UPDATE=no; DO_JAVA=yes; DO_TOMCAT=no; DO_DIRS=no
                EXPLICIT_MODE=yes ;;
            --only-tomcat)
                DO_UPDATE=no; DO_JAVA=no; DO_TOMCAT=yes; DO_DIRS=no
                EXPLICIT_MODE=yes ;;
            --only-dirs)
                DO_UPDATE=no; DO_JAVA=no; DO_TOMCAT=no; DO_DIRS=yes
                EXPLICIT_MODE=yes ;;

            # ── Misc ─────────────────────────────────────────────────────
            -h|--help) usage ;;
            *) die "Unknown option: '$arg'  (try --help)" ;;
        esac
    done
}

# ---------------------------------------------------------------------------
# Distro detection
# ---------------------------------------------------------------------------
detect_distro() {
    [[ -r /etc/os-release ]] || die "Cannot read /etc/os-release; unsupported system."
    # shellcheck disable=SC1091
    . /etc/os-release

    local id_all="${ID:-} ${ID_LIKE:-}"

    if command -v dnf &>/dev/null; then
        PKG_FAMILY="rhel"; PKG_MGR="dnf"
    elif command -v yum &>/dev/null && [[ "${id_all}" =~ (rhel|fedora|centos|rocky|alma) ]]; then
        PKG_FAMILY="rhel"; PKG_MGR="yum"
    elif command -v apt-get &>/dev/null; then
        PKG_FAMILY="debian"; PKG_MGR="apt-get"
    else
        die "Unsupported distro: ID='${ID:-?}', ID_LIKE='${ID_LIKE:-?}'. Need dnf/yum or apt."
    fi

    if [[ "${PKG_FAMILY}" == "rhel" ]]; then
        JAVA_PKGS=(java-17-openjdk java-17-openjdk-devel)
    else
        JAVA_PKGS=(openjdk-17-jdk)
    fi

    log "Detected: ${PRETTY_NAME:-$ID} -> family='${PKG_FAMILY}', pkg manager='${PKG_MGR}'"
}

pkg_update_system() {
    if [[ "${PKG_FAMILY}" == "rhel" ]]; then
        "${PKG_MGR}" update -y
    else
        export DEBIAN_FRONTEND=noninteractive
        "${PKG_MGR}" update -y
        "${PKG_MGR}" upgrade -y
    fi
}

pkg_install() {
    if [[ "${PKG_FAMILY}" == "rhel" ]]; then
        "${PKG_MGR}" install -y "$@"
    else
        export DEBIAN_FRONTEND=noninteractive
        "${PKG_MGR}" install -y "$@"
    fi
}

# ---------------------------------------------------------------------------
# Task 1 — System update
# ---------------------------------------------------------------------------
task_update() {
    log "TASK: System update"
    pkg_update_system
    log "System update complete."
}

# ---------------------------------------------------------------------------
# Task 2 — Install Java JDK 17
# ---------------------------------------------------------------------------
task_java() {
    log "TASK: Install OpenJDK 17"
    pkg_install "${JAVA_PKGS[@]}" curl tar

    # Locate the newly installed java 17 binary directly — do NOT rely on
    # the current PATH default, which may still point to an older JRE/JDK.
    local java17_bin
    if [[ "${PKG_FAMILY}" == "rhel" ]]; then
        java17_bin="$(alternatives --list 2>/dev/null \
            | awk '/^java[[:space:]]/ && /java-17/ {print $3}' | head -1)"
        # Fallback: scan known RHEL JVM path
        [[ -z "${java17_bin}" ]] && \
            java17_bin="$(find /usr/lib/jvm -name java -path '*/java-17*' 2>/dev/null | head -1)"
    else
        java17_bin="$(find /usr/lib/jvm -name java -path '*java-17*' 2>/dev/null | head -1)"
    fi

    [[ -z "${java17_bin}" ]] && die "Could not locate java 17 binary after install."
    log "Found Java 17 binary: ${java17_bin}"

    # Force java 17 as the system default via update-alternatives.
    local alt_cmd
    if command -v update-alternatives &>/dev/null; then
        alt_cmd="update-alternatives"
    elif command -v alternatives &>/dev/null; then
        alt_cmd="alternatives"
    fi

    if [[ -n "${alt_cmd:-}" ]]; then
        log "Setting Java 17 as default via ${alt_cmd}"
        "${alt_cmd}" --set java "${java17_bin}"
        # Also update javac if present alongside java
        local javac17_bin="${java17_bin/\/bin\/java//bin/javac}"
        if [[ -x "${javac17_bin}" ]]; then
            "${alt_cmd}" --set javac "${javac17_bin}" 2>/dev/null || true
        fi
    else
        warn "No alternatives command found; creating symlink manually."
        ln -sf "${java17_bin}" /usr/local/bin/java
    fi

    # Derive JAVA_HOME from the real 17 binary (NOT from PATH, which may be
    # hijacked by a manually-installed JDK under /opt).
    JAVA_HOME="$(dirname "$(dirname "$(readlink -f "${java17_bin}")")")"

    # Verify against the actual 17 binary, not the PATH default.
    log "Verifying the installed Java 17 binary:"
    "${java17_bin}" -version
    "${java17_bin}" -version 2>&1 | grep -q '"17' \
        || die "Resolved binary ${java17_bin} does not report version 17."

    # Make Java 17 win in PATH for all future login shells. A manually
    # installed JDK (e.g. /opt/jdk1.8.0_221) is often prepended to PATH via
    # /etc/profile.d and would otherwise shadow the alternatives-managed
    # /usr/bin/java. Putting JAVA_HOME/bin first guarantees 17 is used.
    log "Writing /etc/profile.d/jdk17.sh to pin JAVA_HOME and PATH"
    cat > /etc/profile.d/jdk17.sh <<EOF
# Managed by install_jdk_tomcat.sh — pin OpenJDK 17 as the default Java.
export JAVA_HOME="${JAVA_HOME}"
export PATH="\${JAVA_HOME}/bin:\${PATH}"
EOF
    chmod 644 /etc/profile.d/jdk17.sh

    # Warn if the CURRENT PATH still resolves java to something other than 17,
    # so the operator knows why their existing shell still shows the old one.
    local current_java
    current_java="$(command -v java 2>/dev/null || true)"
    if [[ -n "${current_java}" ]] && ! "${current_java}" -version 2>&1 | grep -q '"17'; then
        warn "Your CURRENT shell still resolves 'java' to: ${current_java}"
        warn "  (likely a JDK prepended to PATH outside the package manager)."
        warn "  New login shells will use 17 via /etc/profile.d/jdk17.sh."
        warn "  To fix THIS shell now, run:  source /etc/profile.d/jdk17.sh"
        warn "  Tomcat is unaffected: its systemd unit pins JAVA_HOME=${JAVA_HOME}."
    fi

    log "JAVA_HOME=${JAVA_HOME}"
}

# ---------------------------------------------------------------------------
# Task 3 — Install Apache Tomcat (steps 3–11)
# ---------------------------------------------------------------------------
task_tomcat() {
    # Resolve JAVA_HOME if java is already installed but this task runs standalone.
    if command -v java &>/dev/null; then
        JAVA_HOME="${JAVA_HOME:-$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")}"
    else
        die "Java is not installed or not on PATH. Run --java (or default mode) first."
    fi

    # Auto-detect whether CATALINA_HOME is on an NFS mount.
    if [[ -z "${NFS_MOUNT}" ]]; then
        if findmnt -n -o FSTYPE "${CATALINA_HOME}" 2>/dev/null | grep -qi nfs; then
            NFS_MOUNT=yes
        else
            NFS_MOUNT=no
        fi
    fi
    log "NFS_MOUNT=${NFS_MOUNT} (CATALINA_HOME=${CATALINA_HOME})"

    # Step 3 — Create Tomcat system user
    log "TASK: Install Apache Tomcat ${TOMCAT_VERSION}  [step 3/9]"
    log "Step 3/9: Creating '${TOMCAT_USER}' system user"

    # When /opt/tomcat is NFS, use a LOCAL home so the user record doesn't
    # depend on the NFS mount being available at login time.
    mkdir -p "${TOMCAT_LOCAL_HOME}"
    if id "${TOMCAT_USER}" &>/dev/null; then
        warn "User '${TOMCAT_USER}' already exists, skipping."
    else
        if [[ -n "${TOMCAT_UID}" ]]; then
            # Create with an explicit UID to match the NFS file owner.
            useradd -M -U -u "${TOMCAT_UID}" -d "${TOMCAT_LOCAL_HOME}" \
                    -s /bin/false "${TOMCAT_USER}"
        else
            useradd -M -U -d "${TOMCAT_LOCAL_HOME}" -s /bin/false "${TOMCAT_USER}"
        fi
    fi
    id "${TOMCAT_USER}"

    if [[ "${NFS_MOUNT}" == "yes" ]]; then
        warn "CATALINA_HOME is on NFS — skipping chown on ${CATALINA_HOME}."
        warn "Ensure the NFS share is owned/writable by UID=$(id -u "${TOMCAT_USER}") on the NAS side."
    fi

    # Step 4 — Download Tomcat
    log "Step 4/9: Downloading Apache Tomcat ${TOMCAT_VERSION}"
    cd /tmp
    if [[ -f "${TOMCAT_TARBALL}" ]]; then
        warn "${TOMCAT_TARBALL} already present in /tmp, re-using it."
    else
        if ! curl -fSL -o "${TOMCAT_TARBALL}" "${TOMCAT_URL_LIVE}"; then
            warn "Live mirror failed, trying archive..."
            curl -fSL -o "${TOMCAT_TARBALL}" "${TOMCAT_URL_ARCHIVE}" \
                || die "Could not download Tomcat ${TOMCAT_VERSION} from either mirror."
        fi
    fi
    ls -lh "${TOMCAT_TARBALL}"

    # Step 5 — Extract
    log "Step 5/9: Extracting Tomcat to ${CATALINA_HOME}"
    mkdir -p "${CATALINA_HOME}"
    tar -xf "${TOMCAT_TARBALL}" -C "${CATALINA_HOME}" --strip-components=1
    ls "${CATALINA_HOME}"

    # Step 6 — Permissions
    log "Step 6/9: Setting ownership and permissions"
    if [[ "${NFS_MOUNT}" == "yes" ]]; then
        warn "Skipping chown on NFS mount ${CATALINA_HOME} (would fail with root_squash)."
        warn "Run this on the NAS or from a host with no_root_squash if needed:"
        warn "  chown -R $(id -u "${TOMCAT_USER}"):$(id -g "${TOMCAT_USER}") ${CATALINA_HOME}"
    else
        chown -R "${TOMCAT_USER}:${TOMCAT_USER}" "${CATALINA_HOME}"
    fi
    chmod +x "${CATALINA_HOME}"/bin/*.sh

    # Create the local PID directory on tmpfs (survives reboots via systemd RuntimeDirectory).
    mkdir -p "${TOMCAT_PID_DIR}"
    chown "${TOMCAT_USER}:${TOMCAT_USER}" "${TOMCAT_PID_DIR}"

    # Step 7 — Systemd service
    log "Step 7/9: Creating systemd service file"
    cat > /etc/systemd/system/tomcat.service <<EOF
[Unit]
Description=Apache Tomcat ${TOMCAT_VERSION}
After=network.target remote-fs.target
# remote-fs.target ensures NFS mounts are available before Tomcat starts.

[Service]
Type=forking

User=${TOMCAT_USER}
Group=${TOMCAT_USER}

# RuntimeDirectory creates /run/tomcat on every boot (tmpfs) and sets ownership.
# This keeps the PID file off NFS where file locks are unreliable.
RuntimeDirectory=tomcat
RuntimeDirectoryMode=0755

Environment="JAVA_HOME=${JAVA_HOME}"
Environment="CATALINA_PID=${TOMCAT_PID_FILE}"
Environment="CATALINA_HOME=${CATALINA_HOME}"
Environment="CATALINA_BASE=${CATALINA_HOME}"
Environment="CATALINA_OPTS=${JVM_OPTS_MEM} -server"
Environment="JAVA_OPTS=-Djava.awt.headless=true -Djava.security.egd=file:/dev/./urandom"

ExecStart=${CATALINA_HOME}/bin/startup.sh
ExecStop=${CATALINA_HOME}/bin/shutdown.sh

RestartSec=10
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

    # Step 8 — Reload systemd
    log "Step 8/9: Reloading systemd daemon"
    systemctl daemon-reload

    # Step 9 — Enable & start
    log "Step 9/9: Enabling and starting Tomcat"
    systemctl enable tomcat
    systemctl restart tomcat
    sleep 3
    systemctl --no-pager status tomcat || true

    # Port check
    log "Verifying Tomcat is listening on port 8080"
    if command -v ss &>/dev/null; then
        ss -tulpn | grep -q ':8080' \
            && echo "OK: Tomcat is LISTENING on 8080" \
            || warn "Port 8080 not detected yet (give it a few more seconds)."
    else
        netstat -tulpn 2>/dev/null | grep ':8080' || warn "netstat/ss not available."
    fi

    # Firewall
    if systemctl is-active --quiet firewalld 2>/dev/null; then
        log "Opening port 8080 in firewalld"
        firewall-cmd --permanent --add-port=8080/tcp
        firewall-cmd --reload
    elif command -v ufw &>/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
        log "Opening port 8080 in ufw"
        ufw allow 8080/tcp
    else
        warn "No active firewalld/ufw detected; ensure port 8080 is open if needed."
    fi
}

# ---------------------------------------------------------------------------
# Task 4 — Create ORM project directory structure
# ---------------------------------------------------------------------------
task_dirs() {
    log "TASK: Create ORM project directory structure under ${CATALINA_HOME}"

    if ! id "${TOMCAT_USER}" &>/dev/null; then
        warn "User '${TOMCAT_USER}' not found; creating it."
        mkdir -p "${TOMCAT_LOCAL_HOME}"
        useradd -M -U -d "${TOMCAT_LOCAL_HOME}" -s /bin/false "${TOMCAT_USER}"
    fi

    # Auto-detect NFS if not already set.
    if [[ -z "${NFS_MOUNT}" ]]; then
        if findmnt -n -o FSTYPE "${CATALINA_HOME}" 2>/dev/null | grep -qi nfs; then
            NFS_MOUNT=yes
        else
            NFS_MOUNT=no
        fi
    fi

    mkdir -p "${ASSETS_DIR}" "${LOGS_DIR}"

    local count=0
    for d in "${PROJECT_ASSET_DIRS[@]}"; do
        mkdir -p "${ASSETS_DIR}/${d}"
        count=$((count + 1))
    done
    log "Created/verified ${count} asset subfolders."

    if [[ "${NFS_MOUNT}" == "yes" ]]; then
        warn "NFS mount detected — skipping chown on project dirs."
        warn "Ensure the NAS share grants write access to UID=$(id -u "${TOMCAT_USER}")."
    else
        chown -R "${TOMCAT_USER}:${TOMCAT_USER}" "${ASSETS_DIR}" "${LOGS_DIR}"
    fi
    chmod -R 755 "${ASSETS_DIR}" "${LOGS_DIR}" 2>/dev/null \
        || warn "chmod on NFS may be restricted; verify permissions on the NAS side."
    log "Project dirs created under ${ASSETS_DIR}"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
[[ $EUID -eq 0 ]] || die "Please run as root (sudo $0)."

parse_args "$@"
detect_distro

# Print the execution plan so the operator can see what will run.
log "Execution plan:"
printf '  %-10s %s\n' \
    "update"  "$(  [[ "${DO_UPDATE}" == "yes" ]] && echo "YES" || echo "skip")" \
    "java"    "$(  [[ "${DO_JAVA}"   == "yes" ]] && echo "YES" || echo "skip")" \
    "tomcat"  "$(  [[ "${DO_TOMCAT}" == "yes" ]] && echo "YES" || echo "skip")" \
    "dirs"    "$( [[ "${DO_DIRS}"   == "yes" ]] && echo "YES" || echo "skip")"

# Interactive dirs prompt — only when running the default pipeline and no
# explicit mode was provided on the command line.
if [[ "${EXPLICIT_MODE}" == "no" && "${DO_DIRS}" == "no" && -t 0 ]]; then
    read -rp $'\nAlso create the ORM project directory structure? [y/N] ' _reply
    [[ "${_reply,,}" == "y" || "${_reply,,}" == "yes" ]] && DO_DIRS=yes
fi

# Execute tasks in order.
[[ "${DO_UPDATE}" == "yes" ]] && task_update
[[ "${DO_JAVA}"   == "yes" ]] && task_java
[[ "${DO_TOMCAT}" == "yes" ]] && task_tomcat
[[ "${DO_DIRS}"   == "yes" ]] && task_dirs

# ---------------------------------------------------------------------------
# Final summary
# ---------------------------------------------------------------------------
SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
log "All done!"
[[ "${DO_TOMCAT}" == "yes" ]] && echo "  Tomcat:         http://${SERVER_IP:-<SERVER_IP>}:8080"
[[ "${DO_DIRS}"   == "yes" ]] && echo "  Project assets: ${ASSETS_DIR}"
[[ "${DO_DIRS}"   == "yes" ]] && echo "  Project logs:   ${LOGS_DIR}"
