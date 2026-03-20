#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="linux-notification-client.service"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
SERVICE_PATH="${SYSTEMD_DIR}/${SERVICE_NAME}"
PYTHON_BIN="${PROJECT_DIR}/.venv/bin/python"
PIP_BIN="${PROJECT_DIR}/.venv/bin/pip"

mkdir -p "${SYSTEMD_DIR}"

if [[ ! -x "${PYTHON_BIN}" ]]; then
  python3 -m venv "${PROJECT_DIR}/.venv"
fi

"${PIP_BIN}" install -r "${PROJECT_DIR}/requirements.txt"

if ! command -v notify-send >/dev/null 2>&1; then
  echo "warning: notify-send not found. Install package libnotify-bin." >&2
fi

if ! command -v mpg123 >/dev/null 2>&1; then
  echo "warning: mpg123 not found. Install it if you want to play mp3 alarms." >&2
fi

sed \
  -e "s|%h/linux-notification-client|${PROJECT_DIR}|g" \
  "${PROJECT_DIR}/deploy/linux-notification-client.service" \
  > "${SERVICE_PATH}"

systemctl --user import-environment DISPLAY DBUS_SESSION_BUS_ADDRESS XAUTHORITY || true
systemctl --user daemon-reload
systemctl --user enable --now "${SERVICE_NAME}"

echo "Installed ${SERVICE_NAME}"
echo "Open http://127.0.0.1:5000 to configure the client"
