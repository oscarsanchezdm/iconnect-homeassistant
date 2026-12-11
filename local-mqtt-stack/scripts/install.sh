#!/usr/bin/env bash
# Install the local Domusa MQTT stack on a Debian/Ubuntu host (or LXC).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MQTT_USER="${MQTT_USER:-ha}"
MQTT_PASS="${MQTT_PASS:-}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root" >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq mosquitto mosquitto-clients python3-paho-mqtt openssl

install -d -m 755 /opt/dps-responder /opt/mqtt-handshake-logger
install -d -m 755 /var/lib/dps-responder
install -d -m 755 /etc/mosquitto/certs /etc/mosquitto/conf.d

install -m 644 "$ROOT/opt/dps-responder/responder.py" /opt/dps-responder/responder.py
install -m 644 "$ROOT/opt/mqtt-handshake-logger/proxy.py" /opt/mqtt-handshake-logger/proxy.py
install -m 644 "$ROOT/mosquitto/conf.d/"*.conf /etc/mosquitto/conf.d/
install -m 644 "$ROOT/systemd/dps-responder.service" /etc/systemd/system/dps-responder.service
install -m 644 "$ROOT/systemd/mqtt-handshake-logger.service" /etc/systemd/system/mqtt-handshake-logger.service

# Do NOT enable Domusa client-cert validation by default.
rm -f /var/lib/dps-responder/require-client-cert

bash "$ROOT/scripts/gen-server-cert.sh" /etc/mosquitto/certs

if [[ ! -f /etc/mosquitto/passwd ]]; then
  if [[ -z "$MQTT_PASS" ]]; then
    MQTT_PASS="$(openssl rand -base64 18)"
    echo "Generated MQTT password for user '${MQTT_USER}': ${MQTT_PASS}"
    echo "Save it for Home Assistant (broker auth)."
  fi
  mosquitto_passwd -b -c /etc/mosquitto/passwd "$MQTT_USER" "$MQTT_PASS"
  chown mosquitto:mosquitto /etc/mosquitto/passwd
  chmod 640 /etc/mosquitto/passwd
fi

systemctl daemon-reload
systemctl enable --now mosquitto
systemctl enable --now mqtt-handshake-logger dps-responder
systemctl restart mosquitto mqtt-handshake-logger dps-responder

echo
echo "Installed. Listening:"
ss -lntp | grep -E ':(1883|8883|8884)\b' || true
echo
echo "Next: point boiler DNS for Azure DPS/Hub hostnames to this host IP."
echo "See local-mqtt-stack/README.md"
