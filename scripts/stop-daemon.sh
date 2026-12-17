#!/bin/bash
# Stops the helper if it is running; safe to run when it is not.
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common"

PIDFILE="${MEDIADIR}/plugindata/fpp-plugin-3117lights/daemon.pid"
if [ -f "${PIDFILE}" ]; then
    PID=$(cat "${PIDFILE}")
    if kill -0 "${PID}" 2>/dev/null && grep -q 3117lights.py "/proc/${PID}/cmdline" 2>/dev/null; then
        kill "${PID}"
    fi
    rm -f "${PIDFILE}"
fi
exit 0
