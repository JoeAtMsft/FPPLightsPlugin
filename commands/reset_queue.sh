#!/bin/bash
# Invoked by FPP (e.g. from the Scheduler as a Command) to clear the 3117
# Lights song request queue. Drops a sentinel file the running daemon polls
# for and clears on its next cycle; MEDIADIR is already set by fppd.
: "${MEDIADIR:?MEDIADIR not set}"
DATADIR="${MEDIADIR}/plugindata/3117Lights"
mkdir -p "${DATADIR}" || exit 1
touch "${DATADIR}/reset_queue" || exit 1
echo "3117 Lights: request queue reset requested"
