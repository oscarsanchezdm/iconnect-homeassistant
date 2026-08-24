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

1. Copia `custom_components/iconnect` a `config/custom_components/` del Home Assistant.
2. Reinicia HA.
3. **Afegeix integració → Domusa iConnect** amb les credencials de l’app.
4. Tria el model de caldera (textos d’alarma E-xx).

## Entitats

- Climate ACS (temp aigua + consigna impuls compartida) i calefacció
- Number: consigna impuls · Select: mode funcionament
- Sensors: exterior, caldera, pressió, pellets, errors/warnings, cendrer…
- Binary: cremador, demandes, antigel, alarma
- Schedule helpers ACS + calefacció (sincronitzats i enllaçats al dispositiu)

Provat amb caldera `<boiler-serial>` (Lab), familia 1, zona CD + ACS.

### Traduccions

Els textos de la UI estan a `strings.json` / `translations/ca.json`. De moment només català; per afegir un idioma, crea `translations/<codi>.json` (còpia de `ca.json`).

### Alarmes

Amb model **BioClass iC DX**, error/warning i el binary Alarma inclouen `title`, `description` i `action`. Canviable a **Opcions**.

## Prova ràpida de l’API

```bash
pip3 install aiohttp
python3 scripts/test_iconnect_api.py TEU_USUARI TEUA_CONTRASENYA
```

## API (v4.2.8)

- `POST /v1/auth/login`
- `GET /v1/usuario/calderas/list`
- `GET|PUT /v2/calderas/{id}/estado`
- `GET /v2/calderas/{id}/configuracion`
- `GET /v2/calderas/{id}/configCaldera` (`programaciones`, `perfiles`)
- `PUT /v2/calderas/{id}/setTempManual` · `setModoPrograma` · `programaciones` · `perfiles/` · `vacaciones`

`modofunccaldera`: `0` off, `1` només cal, `2` hivern, `3` estiu.

Horaris: dies `1`–`7`, períodes en minuts (0–1440). Serveis `iconnect.pull_schedules` / `push_schedules`.
