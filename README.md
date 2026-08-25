# Domusa iConnect for Home Assistant

Integració personalitzada per controlar calderes **Domusa Teknik** amb mòdul **iConnect** des de Home Assistant, usant la mateixa API al núvol que l’app oficial.

> El mòdul Wi‑Fi de la caldera **no exposa una API local**. Tot el control passa pel servei cloud de Domusa.

## Instal·lació

1. Copia la carpeta `custom_components/iconnect` a `config/custom_components/` del teu Home Assistant.
2. Reinicia Home Assistant.
3. Ves a **Configuració → Dispositius i serveis → Afegeix integració → Domusa iConnect**.
4. Introdueix l’usuari i la contrasenya de l’app iConnect.
5. Tria el model de caldera (serveix per als textos d’alarma).

Opcionalment pots canviar l’interval d’actualització a les opcions de la integració.

## Què ofereix

- **Climate** ACS i calefacció (segons zones / família de la caldera)
- **Consigna d’impuls** i **mode de funcionament** (apagat, només calefacció, hivern, estiu)
- Sensors (temperatures, pressió, pellets consumits, nivell cendrer, errors…)
- Binary sensors (cremador, demandes, antigel, alarma)
- Botó per restablir el comptador de pellets consumits
- Sincronització d’horaris ACS i calefacció amb *Schedule helpers* (visibles també al dispositiu)

Cada cicle de polling fa **un GET** d’estat en viu; configuració, comptadors i horaris es refresquen menys sovint.

Els *Schedule helpers* es sincronitzen amb Domusa: un canvi a HA es puja a l’app de seguida (debounce); un canvi a l’app es baixa quan es refresquen els horaris. També pots forçar-ho amb `iconnect.push_schedules` / `iconnect.pull_schedules`.

Les entitats concretes depenen del model i de la configuració de la caldera.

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

- Cal compte iConnect i connexió a Internet a la caldera.
- No és una integració oficial de Domusa.
- Inspirada en l’app iConnect (API REST al núvol Azure).

## Llicència

Ús personal / comunitari. Sense garantia.
