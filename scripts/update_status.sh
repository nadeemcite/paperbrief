#!/usr/bin/env bash
# Refresh var/status.json (shown on /admin/status): runs the tests and ruff, records the commit.
# Usage: scripts/update_status.sh <last finished phase number>   e.g. 1
set -euo pipefail
cd "$(dirname "$0")/.."
phase="${1:?usage: update_status.sh <finished phase number>}"
exec .venv/bin/paperbrief status-update --phase "$phase"
