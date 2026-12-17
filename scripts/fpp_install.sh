#!/bin/bash
# Safe to re-run.
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common" || exit 1

DATADIR="${MEDIADIR}/plugindata/3117Lights"
LOGFILE="${LOGDIR}/plugin-3117Lights.log"
mkdir -p "${DATADIR}" "${LOGDIR}" || exit 1
chmod 700 "${DATADIR}" || exit 1
touch "${LOGFILE}" "${DATADIR}/startup.lock" || exit 1
if id fpp >/dev/null 2>&1; then
	chown -R fpp:fpp "${DATADIR}" || exit 1
	chown fpp:fpp "${LOGFILE}" || exit 1
fi
chmod 664 "${LOGFILE}" || exit 1

# Installation/update can happen while FPPD is already running. Start now;
# reporting remains disabled until explicitly enabled in the settings page.
/bin/bash "$(dirname "$0")/stop-daemon.sh" || exit 1
exec /bin/bash "$(dirname "$0")/postStart.sh"
