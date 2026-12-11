# Domusa iConnect for Home Assistant

Integració personalitzada per controlar calderes **Domusa Teknik** amb mòdul **iConnect** des de Home Assistant.

Suporta dos modes:

- **MQTT local** — llegeix `domusa/#` del broker (decoder DPS/IoT) i escriu a `domusa/set/...`
- **Núvol iConnect** — la mateixa API Azure que l’app oficial

## Instal·lació

1. Copia la carpeta `custom_components/iconnect` a `config/custom_components/` del teu Home Assistant.
2. Reinicia Home Assistant.
3. Ves a **Configuració → Dispositius i serveis → Afegeix integració → Domusa iConnect**.
4. Tria **MQTT local** o **Núvol**.
5. En mode local cal tenir la integració MQTT d’HA connectada al broker del decoder.
6. Tria el model de caldera (serveix per als textos d’alarma).

Pots canviar el mode i l’interval d’actualització a les opcions de la integració.

## Què ofereix

- **Climate** ACS i calefacció (segons zones / família de la caldera)
- **Consigna d’impuls** i **mode de funcionament** (apagat, només calefacció, hivern, estiu)
- Sensors (temperatures, pressió, pellets consumits, nivell cendrer, errors…)
- Binary sensors (cremador, demandes, antigel, alarma)
- Botó per restablir el comptador de pellets consumits
- Sincronització d’horaris ACS i calefacció amb *Schedule helpers* (mode núvol)

En mode núvol, cada cicle de polling fa **un GET** d’estat en viu; configuració, comptadors i horaris es refresquen menys sovint. El núvol Domusa sovint només renova el `unixtime` cada ~20 min; la integració tolera aquest ritme abans de marcar entitats com a no disponibles.

Els *Schedule helpers* (núvol) es sincronitzen amb Domusa: un canvi a HA es puja a l’app de seguida (debounce); un canvi a l’app es baixa quan es refresquen els horaris. També pots forçar-ho amb `iconnect.push_schedules` / `iconnect.pull_schedules`.

## Alarmes

Si tries un model amb catàleg (p.ex. BioClass iC DX), els sensors d’error/warning i el binary d’alarma poden mostrar títol, descripció i acció recomanada.

## Traduccions

La UI està en català (`translations/ca.json`). Per afegir un idioma, copia aquest fitxer a `translations/<codi>.json` i tradueix els textos.

## Serveis

| Servei | Descripció |
|--------|------------|
| `iconnect.pull_schedules` | Baixa els horaris de Domusa cap als Schedule d’HA |
| `iconnect.push_schedules` | Puja els Schedule d’HA cap a Domusa |

## Prova de l’API (opcional)

```bash
pip3 install aiohttp
python3 scripts/test_iconnect_api.py TEU_USUARI TEUA_CONTRASENYA
```

## Notes

- Mode local: el decoder ha de publicar a `domusa/#`; l’escriptura va a `domusa/set/...` (alguns camps encara provisionals).
- Mode núvol: cal compte iConnect i Internet a la caldera.
- No és una integració oficial de Domusa.

## Llicència

Ús personal / comunitari. Sense garantia.
