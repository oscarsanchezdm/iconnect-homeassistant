# Domusa iConnect → Home Assistant

Integració custom basada en enginyeria inversa de les apps **iConnect 3.3.2** i **4.2.8**.

## Realitat tècnica

| Què | Resultat |
|-----|----------|
| IP `<boiler-ip>` | Mòdul **Espressif** (Wi‑Fi), visible a l’ARP |
| Ports TCP locals | **Cap obert** (1–1024 + MQTT/HTTP comuns) |
| App mòbil | Només parla amb `https://ic-api-app.azurewebsites.net/api` |
| Control real | Núvol Azure → caldera (no API LAN) |

Control 100% local sense núvol requeriria tap Modbus a la placa (com els projectes Bioclass HM) o firmware custom al mòdul ESP. Aquesta integració usa **l’API cloud oficial** que usa l’app.

## Instal·lació

1. Copia `custom_components/iconnect` a la carpeta `config/custom_components/` del teu Home Assistant.
2. Reinicia HA.
3. **Configuració → Dispositius i serveis → Afegeix integració → Domusa iConnect**.
4. Introdueix usuari i contrasenya de l’app iConnect.
5. Tria el **model de caldera** (p.ex. BioClass iC DX) per traduir els codis d’alarma.

## Entitats

- **Climate** ACS: rodeta amb temp real (`temprealacs`) i consigna d’impuls (`tempconsignaacs`, 40–75 °C, salt 5); presets eco/plus/programa/manual
- **Climate** calefacció: on/off + presets (sense temperatures si és mode termòstat de contacte)
- **Number** consigna d’impuls calefacció (`tempconsignacd`, 40–75 °C, salt 5)
- **Select** mode: apagat / només calefacció / hivern / estiu
- Sensors: exterior, temp caldera, pressió, pellets, **codi error/warning** (amb títol i descripció si hi ha model), cenicero…
- Binary: cremador, demanda ACS/calefacció, **alarma** (atributs amb detall E-xx)

Provat amb caldera `<boiler-serial>` (Lab), familia 1, 1 zona CD + ACS.

### Alarmes (v0.5+)

Els camps `error` / `warning` de l’API són números (p.ex. `19` → **E-19**). Amb model **BioClass iC DX**, el sensor i el binary «Alarma» afegeixen atributs `title`, `description` i `action` (textos de l’app + manual). Es pot canviar el model a **Opcions** de la integració.

## Prova ràpida de l’API (fora de HA)

```bash
pip3 install aiohttp
python3 scripts/test_iconnect_api.py TEU_USUARI TEUA_CONTRASENYA
```

## API (v4.2.8)

- `POST /v1/auth/login`
- `GET /v1/usuario/calderas/list`
- `GET|PUT /v2/calderas/{id}/estado`
- `GET /v2/calderas/{id}/configuracion`
- `GET /v2/calderas/{id}/configCaldera` (inclou `programaciones` i `perfiles`)
- `PUT /v2/calderas/{id}/setTempManual` `{zona, newModo}`
- `PUT /v2/calderas/{id}/setModoPrograma` `{zona, newModo}`
- `PUT /v2/calderas/{id}/programaciones` `{ACS|calefaccion1|…: {1:[…], …, 7:[…]}}`
- `PUT /v2/calderas/{id}/perfiles/` `{acs|cd|cm1|cm2: …}`
- `PUT /v2/calderas/{id}/vacaciones`

`modofunccaldera`: `0` off, `1` només cal, `2` hivern, `3` estiu.

### Programació horària

Sí, l’API ho permet (el mateix que l’app). Cada programa és un mapa de dies `1`–`7` (dilluns–diumenge) amb períodes `{timeStart, timeEnd}` en **minuts des de mitjanit** (0–1440).

Tipus habituals: `ACS`, `calefaccion1`…`calefaccion5`, `recirculacionACS`, `pellets`, `caldera`.

**A HA (v0.4+):** la integració crea dos *Schedule helpers* editables:

- `schedule.iconnect_acs_…` — ACS  
- `schedule.iconnect_calefaccio_…` — calefacció (programa actiu de la zona directa)

Conversió automàtica Domusa ↔ HA. Cada poll:

1. Si la caldera ha canviat (app) → s’actualitza el Schedule HA  
2. Si has editat el Schedule a HA → es puja a Domusa  

Serveis manuals: `iconnect.pull_schedules` / `iconnect.push_schedules`.

Edita els horaris a **Configuració → Dispositius i serveis → Ajudants → Schedule**.
