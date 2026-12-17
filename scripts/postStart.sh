#!/bin/bash
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common"

REPO=fpp-plugin-3117lights
PIDFILE="${MEDIADIR}/plugindata/${REPO}/daemon.pid"

if [ -f "${PIDFILE}" ] && kill -0 "$(cat "${PIDFILE}")" 2>/dev/null; then
    exit 0
fi

export MEDIADIR LOGDIR
nohup python3 "${MEDIADIR}/plugins/${REPO}/daemon/3117lights.py" >/dev/null 2>&1 &
exit 0
