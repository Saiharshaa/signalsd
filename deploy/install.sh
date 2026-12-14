#!/usr/bin/env bash
# Install signalsd as hardened systemd timers on Debian/Ubuntu. Run as root from the repo root.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root"; exit 1; }
SRC=$(cd "$(dirname "$0")/.." && pwd)

id signalsd &>/dev/null || useradd --system --home /var/lib/signalsd --shell /usr/sbin/nologin signalsd
dpkg -s python3-venv curl &>/dev/null || { apt-get update -qq && apt-get install -y -qq python3-venv curl >/dev/null; }

# code only: never copy a dev venv, local data or secrets into /opt
rm -rf /opt/signalsd && install -d -o root -g root -m 755 /opt/signalsd
tar -C "$SRC" --exclude=.venv --exclude=data --exclude=.git --exclude=.env --exclude='__pycache__' -cf - . | tar -C /opt/signalsd -xf -
python3 -m venv /opt/signalsd/.venv && /opt/signalsd/.venv/bin/pip install -q --upgrade pip && /opt/signalsd/.venv/bin/pip install -q /opt/signalsd

install -d -m 750 -o root -g signalsd /etc/signalsd
if [[ ! -f /etc/signalsd/env ]]; then
  install -m 640 -o root -g signalsd /dev/null /etc/signalsd/env
  cat > /etc/signalsd/env <<'ENV'
ANTHROPIC_API_KEY=
SEC_USER_AGENT=Your Name you@example.com
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
SIGNALSD_ALERT_MIN=4
ENV
  echo "edit /etc/signalsd/env, then re-run this script"
fi

install -m 644 "$SRC"/deploy/systemd/*.service "$SRC"/deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now signalsd-poll.timer signalsd-collect.timer signalsd-prices.timer signalsd-health.timer
systemctl list-timers 'signalsd-*' --no-pager
