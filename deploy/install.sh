#!/usr/bin/env bash
# Install signalsd as hardened systemd timers on Debian/Ubuntu. Run as root from the repo root.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root"; exit 1; }
SRC=$(cd "$(dirname "$0")/.." && pwd)

id signalsd &>/dev/null || useradd --system --home /var/lib/signalsd --shell /usr/sbin/nologin signalsd
command -v uv >/dev/null || { apt-get update -qq && apt-get install -y -qq curl ca-certificates >/dev/null;
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh; }

install -d -o root -g root -m 755 /opt/signalsd
rsync -a --delete --exclude .venv --exclude data --exclude .git "$SRC"/ /opt/signalsd/ 2>/dev/null || cp -r "$SRC"/. /opt/signalsd/
(cd /opt/signalsd && UV_PYTHON_INSTALL_DIR=/opt/signalsd/.python uv venv -q --python 3.12 .venv && uv pip install -q --python .venv/bin/python .)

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
