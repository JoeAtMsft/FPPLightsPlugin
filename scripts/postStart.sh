#!/bin/bash
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common" || exit 1

REPO=3117Lights
DATADIR="${MEDIADIR}/plugindata/${REPO}"
PIDFILE="${DATADIR}/daemon.pid"
# The Plugin Manager's install directory need not match our settings namespace.
PLUGIN_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)" || exit 1
LOGFILE="${LOGDIR}/plugin-${REPO}.log"

mkdir -p "${DATADIR}" "${LOGDIR}" || exit 1
chmod 700 "${DATADIR}" || exit 1
# Serialize launch attempts from FPPD and the settings page. Do not let the
# background process inherit this lock or the web request's stdin/stdout.
exec 9>"${DATADIR}/startup.lock" || exit 1
flock -w 5 9 || exit 1

is_running() {
    local pid
    pid=$(cat "${PIDFILE}" 2>/dev/null) || return 1
    [[ "${pid}" =~ ^[0-9]+$ ]] && [ "${pid}" -gt 1 ] || return 1
    kill -0 "${pid}" 2>/dev/null && grep -q '3117lights.py' "/proc/${pid}/cmdline" 2>/dev/null
}

is_running && exit 0

# Keep interpreter/path/permission errors even if Python cannot set up logging.
exec 8>>"${LOGFILE}" || exit 1
printf '%s INFO launching helper from %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "${PLUGIN_DIR}" >&8
command -v python3 >/dev/null 2>&1 || { echo 'ERROR: python3 is not installed' >&8; exit 1; }

export MEDIADIR LOGDIR
nohup python3 -u "${PLUGIN_DIR}/daemon/3117lights.py" </dev/null >&8 2>&1 8>&- 9>&- &
child=$!
for ((attempt=0; attempt<30; attempt++)); do
    is_running && exit 0
    kill -0 "${child}" 2>/dev/null || break
    sleep 0.1
done
echo 'ERROR: helper did not create a live PID file; check the startup errors above' >&8
exit 1
