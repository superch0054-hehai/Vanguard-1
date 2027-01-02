#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required." >&2
  exit 1
fi

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="/opt/metal-importer"
CONFIG_DIR="/etc/metal-importer"
STATE_DIR="/var/lib/metal-importer"

if ! id -u metal-importer >/dev/null 2>&1; then
  useradd --system --home-dir "${STATE_DIR}" --shell /usr/sbin/nologin metal-importer
fi

install -d -m 0755 "${APP_DIR}" "${APP_DIR}/metal_importer"
install -d -m 0755 "${APP_DIR}/vendor" "${APP_DIR}/wheels"
install -d -m 0755 "${CONFIG_DIR}"
install -d -m 0750 -o metal-importer -g metal-importer \
  "${STATE_DIR}" "${STATE_DIR}/staging" "${STATE_DIR}/archive"

install -m 0644 "${SOURCE_DIR}/metal_importer/"*.py "${APP_DIR}/metal_importer/"
install -m 0644 "${SOURCE_DIR}/requirements-metal.txt" "${APP_DIR}/requirements-metal.txt"
install -m 0644 "${SOURCE_DIR}/wheels/"*.whl "${APP_DIR}/wheels/"
if [[ ! -f "${CONFIG_DIR}/config.toml" ]]; then
  install -m 0644 "${SOURCE_DIR}/metal_importer/config.example.toml" \
    "${CONFIG_DIR}/config.toml"
fi

if ! PYTHONPATH="${APP_DIR}/vendor" python3 -c "import taosws" >/dev/null 2>&1; then
  wheels=("${APP_DIR}/wheels"/taos_ws_py-0.7.1-*.whl)
  if [[ ! -f "${wheels[0]}" ]]; then
    echo "taos-ws-py 0.7.1 wheel is missing from the deployment bundle." >&2
    exit 1
  fi
  python3 -m zipfile -e "${wheels[0]}" "${APP_DIR}/vendor"
fi

PYTHONPATH="${APP_DIR}/vendor" python3 -c "import taosws" >/dev/null
install -m 0600 "${SOURCE_DIR}/deploy/metal-importer.env.example" \
  "${CONFIG_DIR}/env.example"

install -m 0644 "${SOURCE_DIR}/deploy/metal-importer.service" \
  /etc/systemd/system/metal-importer.service
install -m 0644 "${SOURCE_DIR}/deploy/metal-importer-worker.service" \
  /etc/systemd/system/metal-importer-worker.service
systemctl daemon-reload

if [[ ! -f "${CONFIG_DIR}/env" ]]; then
  echo
  echo "Installation copied. Before starting services, run:"
  echo "  install -m 0600 ${CONFIG_DIR}/env.example ${CONFIG_DIR}/env"
  echo "  vi ${CONFIG_DIR}/env"
  echo "  vi ${CONFIG_DIR}/config.toml"
  echo "  systemctl enable --now metal-importer metal-importer-worker"
  exit 0
fi

if grep -q 'REPLACE_ME' "${CONFIG_DIR}/env"; then
  echo "${CONFIG_DIR}/env still contains REPLACE_ME. Services were not started." >&2
  exit 1
fi

chown root:root "${CONFIG_DIR}/env"
chmod 0600 "${CONFIG_DIR}/env"
systemctl enable --now metal-importer.service metal-importer-worker.service
systemctl --no-pager --full status metal-importer.service metal-importer-worker.service

