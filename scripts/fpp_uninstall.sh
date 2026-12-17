#!/bin/bash
# Safe to run more than once.
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common"

REPO=3117Lights
/bin/bash "$(dirname "$0")/stop-daemon.sh" || exit 1

if [ "${FPP_PLUGIN_REINSTALL:-0}" != "1" ]; then
    rm -rf "${MEDIADIR}/plugindata/${REPO}"
    rm -f "${MEDIADIR}/config/plugin.${REPO}"
fi
exit 0
