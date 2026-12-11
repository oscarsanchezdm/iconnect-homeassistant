#!/usr/bin/env bash
# Generate a self-signed TLS server cert for the local MQTT front proxy.
# The Domusa iConnect module accepts this (it does not require Domusa CA material).
set -euo pipefail

DEST_DIR="${1:-/etc/mosquitto/certs}"
CN="${2:-ic-iot-hub.azure-devices.net}"
DAYS="${3:-3650}"

mkdir -p "$DEST_DIR"
chmod 755 "$DEST_DIR"

KEY="$DEST_DIR/server.key"
CRT="$DEST_DIR/server.crt"

if [[ -f "$KEY" && -f "$CRT" ]]; then
  echo "Already present: $KEY / $CRT (remove them to regenerate)"
  exit 0
fi

openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$KEY" \
  -out "$CRT" \
  -days "$DAYS" \
  -subj "/CN=${CN}/O=Local Domusa MQTT/C=ES" \
  -addext "subjectAltName=DNS:${CN},DNS:global.azure-devices-provisioning.net"

chmod 640 "$KEY"
chmod 644 "$CRT"
# Prefer mosquitto ownership when available
if id mosquitto >/dev/null 2>&1; then
  chown mosquitto:mosquitto "$KEY" "$CRT" 2>/dev/null || true
fi

echo "Wrote $CRT and $KEY (CN=$CN, ${DAYS}d)"
