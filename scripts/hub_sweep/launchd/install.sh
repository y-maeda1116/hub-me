#!/bin/bash
# Register the daily sweep with launchd, or show or remove the registration.
#
#   scripts/hub_sweep/launchd/install.sh               write the job file and load it
#   scripts/hub_sweep/launchd/install.sh --print       show the job file and exit
#   scripts/hub_sweep/launchd/install.sh --uninstall   unload the job and delete the job file
#
# The work is in scripts/hub_sweep/schedule.py; this file is the documented
# command. Read docs/HUB-SWEEP.md for what a load starts and when.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"

if [ "${1:-}" = "--uninstall" ]; then
  exec python3 "${here}/../run.py" uninstall
fi
exec python3 "${here}/../run.py" install "$@"
