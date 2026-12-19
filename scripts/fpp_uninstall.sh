#!/bin/bash
DIR="$(cd "$(dirname "$0")/.." && pwd)"
SUDO=""; [ "$(id -u)" != "0" ] && SUDO="sudo -n"
$SUDO systemctl disable --now fpp-mailbox >/dev/null 2>&1
$SUDO rm -f /etc/systemd/system/fpp-mailbox.service
$SUDO systemctl daemon-reload >/dev/null 2>&1
$SUDO pkill -f "$DIR/mailbox.py" 2>/dev/null
$SUDO rm -f /home/fpp/media/config/fpp-mailbox.token
exit 0
