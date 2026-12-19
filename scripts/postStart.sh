#!/bin/bash
# Run by FPP after fppd starts, by fpp_install.sh, and by the Mailbox page after saving settings.
# Must return at once and never wait on systemd (see fpp-house-scores, Dec 16: blocking here deadlocks fppd).
# The service does not depend on fppd, so the mailbox keeps working even if fppd is down.
DIR="$(cd "$(dirname "$0")/.." && pwd)"
(
LOG=/home/fpp/media/logs/fpp-mailbox.log
UNIT=/etc/systemd/system/fpp-mailbox.service
SUDO=""; [ "$(id -u)" != "0" ] && SUDO="sudo -n"
$SUDO touch "$LOG"; $SUDO chmod 666 "$LOG" 2>/dev/null
TOK=/home/fpp/media/config/fpp-mailbox.token
[ -f "$TOK" ] && $SUDO chmod 600 "$TOK" 2>/dev/null
if command -v systemctl >/dev/null 2>&1; then
    if ! grep -q "$DIR/mailbox.py" "$UNIT" 2>/dev/null; then
        $SUDO tee "$UNIT" >/dev/null <<UNITEOF
[Unit]
Description=FPP Mailbox (FPP plugin fpp-mailbox)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 $DIR/mailbox.py
Restart=always
RestartSec=30
User=root

[Install]
WantedBy=multi-user.target
UNITEOF
        $SUDO systemctl daemon-reload
        $SUDO systemctl enable fpp-mailbox >/dev/null 2>&1
    fi
    $SUDO systemctl --no-block restart fpp-mailbox
else
    $SUDO pkill -f "$DIR/mailbox.py" 2>/dev/null; sleep 1
    nohup $SUDO /usr/bin/python3 "$DIR/mailbox.py" >/dev/null 2>&1 &
fi
) </dev/null >/dev/null 2>&1 &
disown 2>/dev/null
exit 0
