#!/usr/bin/env bash
set -euo pipefail
if [[ $(id -u) -ne 0 ]]; then
  echo "Run with sudo: sudo bash install_vm.sh" >&2
  exit 1
fi
SRC=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mkdir -p /opt/payments-api
cp "$SRC/app.py" "$SRC/requirements.txt" /opt/payments-api/
if [[ ! -x /opt/payments-api/.venv/bin/python ]]; then
  python3 -m venv /opt/payments-api/.venv
fi
/opt/payments-api/.venv/bin/pip install -q -r /opt/payments-api/requirements.txt
cp "$SRC/systemd/payments-api.service" /etc/systemd/system/payments-api.service
systemctl daemon-reload
systemctl enable --now payments-api.service
echo "payments-api.service installed and started."
