#!/bin/bash
# Safe to re-run.
: "${FPPDIR:=/opt/fpp}"
. "${FPPDIR}/scripts/common"

DATADIR="${MEDIADIR}/plugindata/3117Lights"
mkdir -p "${DATADIR}"
chmod 700 "${DATADIR}"
id fpp >/dev/null 2>&1 && chown -R fpp:fpp "${DATADIR}"
exit 0
