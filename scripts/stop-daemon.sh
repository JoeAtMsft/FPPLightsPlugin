#!/bin/bash
# Stops the helper if it is running; safe to run when it is not.
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common" || exit 1

PIDFILE="${MEDIADIR}/plugindata/3117Lights/daemon.pid"
if [ -f "${PIDFILE}" ]; then
    PID=$(cat "${PIDFILE}")
    if [[ "${PID}" =~ ^[0-9]+$ ]] && [ "${PID}" -gt 1 ] && kill -0 "${PID}" 2>/dev/null && grep -q 3117lights.py "/proc/${PID}/cmdline" 2>/dev/null; then
        kill "${PID}" || exit 1
        # Allow in-flight HTTP calls to finish before an update starts a replacement.
        for ((attempt=0; attempt<150; attempt++)); do
            kill -0 "${PID}" 2>/dev/null || break
            grep -q 3117lights.py "/proc/${PID}/cmdline" 2>/dev/null || break
            sleep 0.1
        done
        if kill -0 "${PID}" 2>/dev/null && grep -q 3117lights.py "/proc/${PID}/cmdline" 2>/dev/null; then
            echo '3117 Lights helper did not stop; refusing to remove its PID file' >&2
            exit 1
        fi
    fi
    rm -f "${PIDFILE}"
fi
exit 0
