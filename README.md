# Domusa iConnect for Home Assistant

Custom integration to control **Domusa Teknik** boilers with an **iConnect** module from Home Assistant.

**Frame byte map (family 1):** see [`docs/frames.md`](docs/frames.md) for ESTADO_R / ESTADO_W offsets and value meanings.

**Local C2D probes + Azure TLS sizes:** [`docs/c2d-attempts.md`](docs/c2d-attempts.md) (formats tried, 107 / 163 byte captures, negative results).

## Connection modes

| Mode | Read | Write | When to use |
|------|------|-------|-------------|
| **iConnect cloud** | Yes | Yes (Domusa REST API) | While Domusa’s cloud is still online |
| **Local MQTT** | Yes | **No** (read-only) | Cloud independence / when the cloud fails |

The boiler Wi‑Fi module (ESP32 / Azure IoT) **does not expose a local HTTP API**. In local mode we emulate Azure DPS + IoT Hub with our own MQTT broker and decoder; telemetry arrives, but **commands are not applied yet**.

## Installation

1. Copy `custom_components/iconnect` into your Home Assistant `config/custom_components/`.
2. Restart Home Assistant.
3. **Settings → Devices & services → Add integration → Domusa iConnect**.
4. Choose **Cloud** or **Local MQTT**.
5. Local mode: Home Assistant’s MQTT integration must point at the broker where the decoder publishes (`domusa/#`).
6. Pick the boiler model (alarm text mapping).

You can change mode and poll interval in the integration options.

## What you get

- **Climate** for DHW (ACS) and heating
- Flow setpoint and operating mode (off / heating only / winter / summer)
- Sensors (temperatures, pressure, pellets, ash pan, errors…)
- Binary sensors (burner, demands, frost protection, alarm)
- Button to reset the pellet counter
- Schedule sync with *Schedule helpers* (**cloud mode only**)

In cloud mode Domusa often refreshes `unixtime` only about every ~20 minutes; the integration tolerates that before marking entities unavailable.

## Local MQTT (read-only): what works

Deployment is documented under **[`local-mqtt-stack/`](local-mqtt-stack/)**: TLS proxy + DPS/IoT Hub responder + Mosquitto (e.g. on a Proxmox LXC).

The boiler:

1. Resolves DNS to your host (`ic-iot-hub.azure-devices.net` / DPS).
2. Connects with TLS to `:8883` (**no client certificate**; a self-signed server cert from install is enough).
3. Completes emulated DPS → IoT Hub.
4. Publishes hex frames to `devices/<id>/messages/events/` (types `01` ESTADO_R, `03` CONFIG_R, `06` CONTADORES_R…).
5. The decoder republishes to `domusa/#` for Home Assistant.

**Read: OK.** Temperatures, modes, pressure, etc. arrive locally. Domusa certificates are **not** published in this repo.

## Local MQTT: what is missing for writes

iConnect app commands **do not go over MQTT from the phone**. The app calls `PUT /v2/calderas/{id}/estado` (and related endpoints) on Domusa’s Azure API. The **private backend** turns that JSON patch into a **cloud-to-device (C2D)** MQTT message to the boiler.

### What we already know

- The boiler subscribes to:
  - `devices/<id>/messages/devicebound/#`
  - `$iothub/twin/res/#`
  - `$iothub/twin/PATCH/properties/desired/#`
  - `$iothub/methods/POST/#`
- Twin desired and direct methods **do not** change boiler mode (tested).
- The correct channel is **C2D `devicebound`**.
- Real Azure captures (TLS record → MQTT size): **163** bytes (manual/program) and **107** bytes (off). Size-matched local reconstructions still do not apply — full catalogue: [`docs/c2d-attempts.md`](docs/c2d-attempts.md).
- Official `ESTADO_W` (`@domusa/hexframes`, family 1) is a **27-byte** frame, type `0x02`, with fields such as `modofunccaldera`, setpoints, manual/program bits, `E_cManProg*`, etc. Full layout: [`docs/frames.md`](docs/frames.md).
- We have sent many wrappers that get a boiler PUBACK (MQTT accepts the message) but **no state change** (`work_mode` / sensors do not move).

### What we **do not** have (blocker)

1. The **exact C2D payload** produced by Domusa’s backend (JSON wrapper + hex/`ESTADO_W` + topic property bag).
2. Possibly **bytes/semantics** inside the frame that firmware validates and we do not reproduce correctly.
3. **Firmware / client private key** of the ESP module: without that we cannot:
   - decrypt real Azure C2D beyond TLS metadata, or
   - emulate the boiler on Azure to sniff cleartext C2D when the app sends a command.

The technician app **iC Config** (`es.domusa.iCConfig`) flashes firmware over **Bluetooth BluFi** from a local file; it does **not** contain OTA URLs or the module binary.

### How you can help

If you have a Domusa iConnect and want to collaborate:

- **Cleartext C2D capture** (module UART while receiving a cloud command, or firmware/NVS dump with the client key).
- **Firmware** of the Wi‑Fi module (binary used by a technician with iC Config).
- Any internal docs / MQTT traces of the `PUT /estado` → Azure C2D path.
- Confirmation on other models/families whether C2D is raw `02…`, JSON `{"frame":…}`, or another wrapper.

Open an *issue* with captures (C2D PUBLISH hex + full topic; avoid account secrets if possible).

## Local architecture (reference)

```text
Boiler ESP32  --TLS MQTT-->  TLS proxy :8883  -->  Mosquitto :8884
                                ^                      |
                                |                      v
                         DNS override           dps-responder
                         (DPS + IoT Hub)        (decode → domusa/#)
                                                       |
                                                       v
                                                Home Assistant
```

Example Azure client / device id: the module `registrationId` (certificate CN).

## Services

| Service | Description |
|---------|-------------|
| `iconnect.pull_schedules` | Pull Domusa schedules → HA Schedule (cloud) |
| `iconnect.push_schedules` | Push HA Schedule → Domusa (cloud) |

## Cloud API smoke test (optional)

```bash
pip3 install aiohttp
python3 scripts/test_iconnect_api.py YOUR_USER YOUR_PASSWORD
```

## Notes

- Not an official Domusa integration.
- Cloud mode depends on Domusa’s Azure service.
- Local mode: **read-only** until the write C2D format is solved.

## License

Personal / community use. No warranty.

---

# Domusa iConnect per a Home Assistant *(català)*

Integració personalitzada per controlar calderes **Domusa Teknik** amb mòdul **iConnect** des de Home Assistant.

**Mapa de bytes dels frames (família 1):** [`docs/frames.md`](docs/frames.md) (ESTADO_R / ESTADO_W, valors possibles).

**Proves C2D locals + mides TLS d’Azure:** [`docs/c2d-attempts.md`](docs/c2d-attempts.md).

## Modes de connexió

| Mode | Lectura | Escriptura | Quan fer-lo servir |
|------|---------|------------|--------------------|
| **Núvol iConnect** | Sí | Sí (via API REST Domusa) | Mentrestant el núvol Domusa encara funciona |
| **MQTT local** | Sí | **No** (read-only) | Quan vols independència del núvol / el núvol falla |

El mòdul Wi‑Fi de la caldera (ESP32 / Azure IoT) **no exposa una API HTTP local**. En mode local emulem Azure DPS + IoT Hub amb un broker MQTT propi i un decoder; la telemetria arriba, però **les ordres encara no s’apliquen**.

## Instal·lació

1. Copia `custom_components/iconnect` a `config/custom_components/` del teu Home Assistant.
2. Reinicia Home Assistant.
3. **Configuració → Dispositius i serveis → Afegeix integració → Domusa iConnect**.
4. Tria **Núvol** o **MQTT local**.
5. Mode local: cal la integració MQTT d’HA connectada al broker on publica el decoder (`domusa/#`).
6. Tria el model de caldera (textos d’alarma).

Pots canviar mode i interval a les opcions de la integració.

## Què ofereix

- **Climate** ACS i calefacció
- Consigna d’impuls i mode de funcionament (apagat / només calefacció / hivern / estiu)
- Sensors (temperatures, pressió, pellets, cendrer, errors…)
- Binary sensors (cremador, demandes, antigel, alarma)
- Botó de reset del comptador de pellets
- Sincronització d’horaris amb *Schedule helpers* (**només mode núvol**)

En mode núvol, Domusa sovint només renova el `unixtime` de l’estat cada ~20 min; la integració ho tolera abans de marcar entitats com a no disponibles.

## MQTT local (read-only)

Vegeu **[`local-mqtt-stack/`](local-mqtt-stack/)** (proxy TLS + responedor DPS/IoT Hub + Mosquitto). **Lectura OK**; certificats Domusa no es publiquen al repo. **Escriptura** bloquejada pel payload C2D exacte (captures de mida 107/163 B i formats provats: [`docs/c2d-attempts.md`](docs/c2d-attempts.md)).

## Serveis

| Servei | Descripció |
|--------|------------|
| `iconnect.pull_schedules` | Baixa horaris Domusa → Schedule HA (núvol) |
| `iconnect.push_schedules` | Puja Schedule HA → Domusa (núvol) |

## Notes

- No és una integració oficial de Domusa.
- Mode local: **només lectura** fins que es resolgui el format C2D d’escriptura.
- Ús personal / comunitari. Sense garantia.
