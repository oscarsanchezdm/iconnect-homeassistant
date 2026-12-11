# Stack MQTT local (quan el núvol Domusa cau)

Emulació mínima d’**Azure DPS + IoT Hub** perquè el mòdul iConnect publiqui telemetria al teu broker.  
**Lectura: OK. Escriptura C2D: encara no** (vegeu el README principal).

No calen certificats Domusa. La caldera accepta TLS amb un **certificat de servidor autogenerat** i **sense client cert** (mTLS desactivat per defecte).

## Arquitectura

```
Caldera ESP  --TLS:8883-->  proxy.py  --plain:8884-->  Mosquitto
                                      ^
                                      |
                               dps-responder.py
                                      |
                              Mosquitto :1883  -->  Home Assistant (domusa/#)
```

| Port | Què |
|------|-----|
| **8883** | Front TLS (proxy). La caldera hi connecta com si fos Azure. |
| **8884** | Mosquitto en loopback, MQTT en clar (backend del proxy + responder). |
| **1883** | Mosquitto amb usuari/contrasenya per a Home Assistant. |

## Requisits

- Host Debian/Ubuntu (p.ex. LXC Proxmox) amb IP estable a la LAN de la caldera.
- Control del DNS que veu la caldera (router, Pi-hole, dnsmasq…), o hosts locals equivalents.
- Paquets: `mosquitto`, `python3-paho-mqtt`, `openssl` (l’script d’instal·lació els instal·la).

## Desplegament ràpid

Des d’aquest directori, **com a root** al host MQTT:

```bash
chmod +x scripts/*.sh
./scripts/install.sh
# opcional: MQTT_USER=ha MQTT_PASS='secreta' ./scripts/install.sh
```

L’script:

1. Instal·la Mosquitto i dependències.
2. Copia `responder.py`, `proxy.py`, configs i unitats systemd.
3. Genera un **server.crt / server.key** autofirmat a `/etc/mosquitto/certs/` (no es publiquen al repo).
4. Crea `/etc/mosquitto/passwd` si no existeix.
5. Activa `mosquitto`, `mqtt-handshake-logger`, `dps-responder`.
6. **No** crea el flag `require-client-cert` → TLS anònim (sense mTLS).

## DNS (imprescindible)

Fes que la caldera resolgui aquests noms cap a la **IP del host MQTT**:

- `global.azure-devices-provisioning.net`
- `ic-iot-hub.azure-devices.net`

Exemple dnsmasq / Pi-hole (substitueix la IP):

```text
address=/global.azure-devices-provisioning.net/<mqtt-host-ip>
address=/ic-iot-hub.azure-devices.net/<mqtt-host-ip>
```

Reinicia el Wi‑Fi del mòdul o espera el proper reconnect.

## Home Assistant

1. Integració **MQTT** d’HA → broker `IP_MQTT:1883` amb l’usuari/contrasenya creats a l’install.
2. Integració **Domusa iConnect** → mode **MQTT local**, prefix `domusa`.

Hauries de veure topics `domusa/boiler/...` i les entitats omplir-se quan arribi un `ESTADO_R`.

## Certificats

| Fitxer | Al repo? | Notes |
|--------|----------|--------|
| `server.crt` / `server.key` | **No** | Es generen a la màquina amb `scripts/gen-server-cert.sh`. |
| Certificat client Domusa / CA iConnectSigner | **No** | No calen per al mode per defecte. |

Regenerar el cert de servidor:

```bash
rm -f /etc/mosquitto/certs/server.{crt,key}
./scripts/gen-server-cert.sh
systemctl restart mqtt-handshake-logger
```

### Mode opcional amb client cert (avançat)

Només si vols forçar mTLS com Azure:

1. Col·loca una CA PEM a `/opt/mqtt-handshake-logger/client-ca.pem`.
2. `touch /var/lib/dps-responder/require-client-cert`
3. `systemctl restart mqtt-handshake-logger`

Sense aquests dos fitxers, el proxy deixa el client cert en `CERT_NONE`.

## Comprovar

```bash
systemctl status mosquitto mqtt-handshake-logger dps-responder --no-pager
journalctl -u mqtt-handshake-logger -u dps-responder -f
# Quan la caldera connecta hauries de veure BOILER_HANDSHAKE_CAPTURED
mosquitto_sub -h 127.0.0.1 -p 1883 -u ha -P '...' -t 'domusa/#' -v
```

## Layout

```text
local-mqtt-stack/
  opt/dps-responder/responder.py
  opt/mqtt-handshake-logger/proxy.py
  mosquitto/conf.d/          # 1883 autenticat + 8884 anònim loopback
  systemd/                   # dps-responder + mqtt-handshake-logger
  scripts/install.sh
  scripts/gen-server-cert.sh
  README.md
```

## Limitacions

- Telemetria local sí; **ordres cap a la caldera encara no** (falta el payload C2D exacte del backend Domusa).
- El `device_id` s’aprèn del primer registre DPS / telemetria i es desa a `/var/lib/dps-responder/device_id`.
