# Domusa iConnect for Home Assistant

Integració personalitzada per controlar calderes **Domusa Teknik** amb mòdul **iConnect** des de Home Assistant.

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

## MQTT local (read-only): què funciona

El desplegament està documentat a **[`local-mqtt-stack/`](local-mqtt-stack/)**: proxy TLS + responedor DPS/IoT Hub + Mosquitto (p.ex. a un LXC).

La caldera:

1. Resol DNS cap al teu host (`ic-iot-hub.azure-devices.net` / DPS).
2. Connecta per TLS a `:8883` (**sense certificat client**; basta un server cert autofirmat generat a la instal·lació).
3. Completa DPS → IoT Hub emulat.
4. Publica frames hex a `devices/<id>/messages/events/` (tipus `01` ESTADO_R, `03` CONFIG_R, `06` CONTADORES_R…).
5. El decoder els publica a `domusa/#` per a Home Assistant.

**Lectura: OK.** Temperatures, modes, pressió, etc. arriben en local. No es publiquen certificats Domusa al repositori.

## MQTT local: què falta perquè l’escriptura funcioni

Les ordres de l’app iConnect **no van per MQTT des del mòbil**. L’app fa `PUT /v2/calderas/{id}/estado` (i endpoints relacionats) a l’API Azure de Domusa. El **backend privat** converteix aquest patch JSON en un missatge **cloud-to-device (C2D)** cap a la caldera.

### El que ja sabem

- La caldera se subscriu a:
  - `devices/<id>/messages/devicebound/#`
  - `$iothub/twin/res/#`
  - `$iothub/twin/PATCH/properties/desired/#`
  - `$iothub/methods/POST/#`
- Twin desired i direct methods **no canvien** el mode de la caldera (provat).
- El canal correcte és **C2D `devicebound`**.
- Captures reals Azure (TLS record → mida MQTT): ordres típiques ~**163 bytes** MQTT útils (no un paquet fix mínim).
- L’`ESTADO_W` oficial (`@domusa/hexframes`, família 1) és un frame **27 bytes**, tipus `0x02`, amb camps com `modofunccaldera`, consignes, bits manual/programa, `E_cManProg*`, etc.
- Hem enviat variants amb PUBACK de la caldera (MQTT accepta el missatge) però **sense canvi d’estat** (`work_mode` / sensors no es mouen).

### El que **no** tenim (bloqueig)

1. **El payload C2D exacte** que genera el backend Domusa (embolcall JSON + hex/`ESTADO_W` + property bag del topic).
2. Possiblement **bytes/semàntica** dins del frame que el firmware valida i nosaltres no reproduïm bé.
3. **Firmware / clau privada del client** del mòdul ESP: sense això no podem:
   - desencriptar C2D reals d’Azure més enllà de metadades TLS, ni
   - emular la caldera a Azure per esnifar el C2D en clar quan l’app envia una ordre.

L’app tècnica **iC Config** (`es.domusa.iCConfig`) flasheja firmware per **Bluetooth BluFi** amb un fitxer local; **no** conté URLs d’OTA ni el binari del mòdul.

### Com pots ajudar

Si tens una Domusa iConnect i vols col·laborar:

- **Captura C2D en clar** (UART del mòdul mentre reps una ordre del núvol, o dump de firmware/NVS amb la clau client).
- **Firmware** del mòdul Wi‑Fi (binari que usi un tècnic amb iC Config).
- Qualsevol documentació interna / traces MQTT del camí `PUT /estado` → Azure C2D.
- Confirmació en altres models/famílies de si el C2D és raw `02…`, JSON `{"frame":…}`, o un altre embolcall.

Obre un *issue* amb captures (hex del PUBLISH C2D + topic complet, sense secrets de compte si pots evitar-ho).

## Arquitectura local (referència)

```text
Caldera ESP32  --mTLS MQTT-->  proxy TLS :8883  -->  Mosquitto :8884
                                      ^                    |
                                      |                    v
                               DNS override         dps-responder
                               (DPS + IoT Hub)      (decode → domusa/#)
                                                           |
                                                           v
                                                    Home Assistant
```

Device ID d’exemple / client Azure: el `registrationId` del mòdul (CN del certificat).

## Serveis

| Servei | Descripció |
|--------|------------|
| `iconnect.pull_schedules` | Baixa horaris Domusa → Schedule HA (núvol) |
| `iconnect.push_schedules` | Puja Schedule HA → Domusa (núvol) |

## Prova de l’API núvol (opcional)

```bash
pip3 install aiohttp
python3 scripts/test_iconnect_api.py TEU_USUARI TEUA_CONTRASENYA
```

## Notes

- No és una integració oficial de Domusa.
- Mode núvol depèn del servei Azure de Domusa (han anunciat el tancament; per això prioritzem el camí local).
- Mode local: **només lectura** fins que algú resolgui el format C2D d’escriptura.

## Llicència

Ús personal / comunitari. Sense garantia.
