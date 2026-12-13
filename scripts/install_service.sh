#!/usr/bin/env bash
# Install or refresh the Paperbrief systemd user service, then (re)start it.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p var ~/.config/systemd/user
install -m 644 deploy/paperbrief.service ~/.config/systemd/user/paperbrief.service
systemctl --user daemon-reload
systemctl --user enable paperbrief.service >/dev/null
systemctl --user restart paperbrief.service
sleep 2
systemctl --user is-active paperbrief.service
