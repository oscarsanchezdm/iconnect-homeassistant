# Local MQTT stack (when Domusa cloud dies)

Minimal **Azure DPS + IoT Hub** emulation so the iConnect module publishes telemetry to your broker.  
**Read: OK. C2D write: not yet** (see the main README).

Binary frame offsets (ESTADO_R / ESTADO_W): [`docs/frames.md`](../docs/frames.md).  
C2D write attempts + Azure capture sizes: [`docs/c2d-attempts.md`](../docs/c2d-attempts.md).

No Domusa certificates are required. The boiler accepts TLS with an **auto-generated server certificate** and **no client cert** (mTLS off by default).

## Architecture

```
Boiler ESP  --TLS:8883-->  proxy.py  --plain:8884-->  Mosquitto
                                  ^
                                  |
                           dps-responder.py
                                  |
                          Mosquitto :1883  -->  Home Assistant (domusa/#)
```

| Port | Role |
|------|------|
| **8883** | TLS front (proxy). The boiler connects here as if it were Azure. |
| **8884** | Loopback Mosquitto, plaintext MQTT (proxy + responder backend). |
| **1883** | Mosquitto with username/password for Home Assistant. |

## Requirements

- Debian/Ubuntu host (e.g. Proxmox LXC) with a stable IP on the boiler LAN.
- Control of DNS as seen by the boiler (router, Pi-hole, dnsmasq…), or equivalent local hosts.
- Packages: `mosquitto`, `python3-paho-mqtt`, `openssl` (the install script installs them).

## Quick deploy

From this directory, **as root** on the MQTT host:

```bash
chmod +x scripts/*.sh
./scripts/install.sh
# optional: MQTT_USER=ha MQTT_PASS='secret' ./scripts/install.sh
```

The script:

1. Installs Mosquitto and dependencies.
2. Copies `responder.py`, `proxy.py`, configs, and systemd units.
3. Generates a self-signed **server.crt / server.key** under `/etc/mosquitto/certs/` (not in the repo).
4. Creates `/etc/mosquitto/passwd` if missing.
5. Enables `mosquitto`, `mqtt-handshake-logger`, `dps-responder`.
6. Does **not** create `require-client-cert` → anonymous TLS (no mTLS).

## DNS (required)

Make the boiler resolve these names to the **MQTT host IP**:

- `global.azure-devices-provisioning.net`
- `ic-iot-hub.azure-devices.net`

dnsmasq / Pi-hole example (replace the IP):

```text
address=/global.azure-devices-provisioning.net/<mqtt-host-ip>
address=/ic-iot-hub.azure-devices.net/<mqtt-host-ip>
```

Restart the module Wi‑Fi or wait for the next reconnect.

## Home Assistant

1. HA **MQTT** integration → broker `MQTT_IP:1883` with the user/password from install.
2. **Domusa iConnect** integration → **Local MQTT**, prefix `domusa`.

You should see `domusa/boiler/...` topics and entities filling in when an `ESTADO_R` arrives.

## Certificates

| File | In repo? | Notes |
|------|----------|--------|
| `server.crt` / `server.key` | **No** | Generated on the host with `scripts/gen-server-cert.sh`. |
| Domusa client cert / iConnectSigner CA | **No** | Not needed for the default mode. |

Regenerate the server cert:

```bash
rm -f /etc/mosquitto/certs/server.{crt,key}
./scripts/gen-server-cert.sh
systemctl restart mqtt-handshake-logger
```

### Optional client-cert mode (advanced)

Only if you want mTLS like Azure:

1. Place a CA PEM at `/opt/mqtt-handshake-logger/client-ca.pem`.
2. `touch /var/lib/dps-responder/require-client-cert`
3. `systemctl restart mqtt-handshake-logger`

Without those two files, the proxy keeps client certs at `CERT_NONE`.

## Verify

```bash
systemctl status mosquitto mqtt-handshake-logger dps-responder --no-pager
journalctl -u mqtt-handshake-logger -u dps-responder -f
# When the boiler connects you should see BOILER_HANDSHAKE_CAPTURED
mosquitto_sub -h 127.0.0.1 -p 1883 -u ha -P '...' -t 'domusa/#' -v
```

## Layout

```text
local-mqtt-stack/
  opt/dps-responder/responder.py
  opt/mqtt-handshake-logger/proxy.py
  mosquitto/conf.d/          # auth on 1883 + anonymous loopback 8884
  systemd/                   # dps-responder + mqtt-handshake-logger
  scripts/install.sh
  scripts/gen-server-cert.sh
  README.md
```

## Limitations

- Local telemetry yes; **commands to the boiler not yet** (exact Domusa backend C2D payload missing).
- `device_id` is learned from the first DPS registration / telemetry and stored at `/var/lib/dps-responder/device_id`.

---

# Stack MQTT local *(català)*

Emulació mínima d’**Azure DPS + IoT Hub** perquè el mòdul iConnect publiqui telemetria al teu broker.  
**Lectura: OK. Escriptura C2D: encara no** (vegeu el README principal).

No calen certificats Domusa. La caldera accepta TLS amb un **certificat de servidor autogenerat** i **sense client cert** (mTLS desactivat per defecte).

## Desplegament ràpid

```bash
chmod +x scripts/*.sh
./scripts/install.sh
```

## DNS (imprescindible)

Fes que la caldera resolgui cap a la **IP del host MQTT**:

- `global.azure-devices-provisioning.net`
- `ic-iot-hub.azure-devices.net`

## Home Assistant

1. Integració **MQTT** → `IP_MQTT:1883`.
2. **Domusa iConnect** → mode **MQTT local**, prefix `domusa`.

Detall de ports, certificats i comprovacions: secció anglesa més amunt.
