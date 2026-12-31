# daikin2mqtt

Pilote des climatiseurs **Daikin** en **MQTT** par l'API locale de leur adaptateur Wi-Fi, sans cloud, avec les annonces
automatiques pour **Home Assistant**.

- État de chaque unité publié en JSON à intervalle régulier : températures, mode, consigne, ventilation, durées de marche.
- Commandes partielles acceptées : `{"stemp": 22}` suffit, le reste est complété avec l'état actuel de l'unité.
- Identifiant (SSID) de chaque unité trouvé tout seul au premier démarrage.
- Écrit en Rust. Une version Python équivalente est dans [`python/`](python/).

## Adaptateurs compatibles

Il faut un adaptateur qui répond en HTTP simple, sans clé. Pour le savoir, avec l'adresse IP de ton unité :

```bash
curl http://192.168.1.21/common/basic_info
```

Si la réponse commence par `ret=OK,type=aircon`, l'API est la bonne.

| Adaptateur | Compatible |
|---|---|
| BRP069A4x (micrologiciel 4.0.3), BRP069B4x (4.2.303) | oui, utilisés au quotidien |
| autres BRP069A et BRP069B, BRP072A | oui en principe, d'après [pydaikin](https://github.com/fredrike/pydaikin) ; non testés |
| BRP072B, BRP072C | non : HTTPS et clé obligatoires |
| BRP084 et micrologiciel 2.8.0 | non : API différente |

## Installation avec Docker

```bash
git clone https://github.com/Nalexdouze/daikin2mqtt.git
cd daikin2mqtt
cp config.example.json config.json
nano config.json
docker compose up -d --build
```

La première construction compile le programme : compte plusieurs minutes sur un nano-ordinateur.

Sans Docker : `cargo build --release`, puis `target/release/daikin2mqtt config.json`.

## Configuration

| Clé | Défaut | Rôle |
|---|---|---|
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING` ou `ERROR` |
| `mqtt.broker`, `mqtt.port` | `localhost`, `1883` | broker MQTT (dans un conteneur, `localhost` désigne le conteneur) |
| `mqtt.username`, `mqtt.password` | | facultatifs |
| `mqtt.prefix_topic` | `daikin` | début des sujets |
| `daikin.status_period` | `300` | intervalle entre deux lectures de l'état (s) |
| `daikin.basic_info_period` | `3600` | intervalle entre deux lectures de `basic_info` (s) |
| `inverters[].ip_addr` | | adresse IP de l'unité, à rendre fixe dans ta box ou ton routeur |
| `inverters[].friendly_name` | | nom affiché dans Home Assistant |
| `inverters[].ssid` | | identifiant dans les sujets ; laisse vide, il est lu puis enregistré dans `config.json` |
| `homeassistant.discovery_prefix` | `homeassistant` | préfixe des annonces Home Assistant |

## Sujets publiés

| Sujet | Contenu |
|---|---|
| `daikin/<ssid>/sensor` | `htemp` (intérieur), `otemp` (extérieur), `hhum` (humidité), `cmpfreq` (compresseur) |
| `daikin/<ssid>/control` | `pow`, `mode`, `stemp`, `f_rate`, `f_dir`… |
| `daikin/<ssid>/week_power` | durées de marche (minutes) |
| `daikin/<ssid>/basic` | informations de l'adaptateur (message retenu) |
| `daikin/<ssid>/friendly_name` | nom donné dans `config.json` (message retenu) |

Les valeurs sont publiées en texte, telles que l'unité les donne ; `-` devient `null`.

## Commandes

Sur `daikin/<ssid>/command`, un objet JSON avec un ou plusieurs champs :

| Champ | Valeurs |
|---|---|
| `pow` | `0` arrêt, `1` marche |
| `mode` | `0` auto, `2` déshumidification, `3` froid, `4` chaud, `6` ventilation |
| `stemp` | consigne en °C |
| `f_rate` | `A` auto, `B` silence, `3` à `7` vitesses 1 à 5 |
| `f_dir` | `0` arrêt, `1` vertical, `2` horizontal, `3` les deux |

```bash
mosquitto_pub -h 192.168.1.10 -t daikin/DaikinAP12345/command -m '{"pow": 1, "mode": 4, "stemp": 21}'
```

L'état réel est relu et republié environ une seconde après la commande.

Trois sujets servent à l'entité climat de Home Assistant : `mode/set` (`off`, `auto`, `cool`, `dry`, `heat`,
`fan_only`), `temperature/set` et `fan_mode/set` (`auto`, `silent`, `1` à `5`).

## Bon à savoir

- Le sujet `basic` reprend tout ce que l'adaptateur donne, y compris ses champs `id` et `pw` (compte Daikin) s'ils sont
  remplis : protège ton broker et masque-les avant de partager une capture.
- Une unité sans `ssid` et injoignable au démarrage est ignorée jusqu'au redémarrage du programme.
- Un changement fait à la télécommande apparaît à la lecture suivante (`status_period`).
- Certaines unités n'ont pas de sonde d'humidité, et la température extérieure peut manquer quand l'unité est arrêtée.

## Essais

```bash
cargo test
cargo build && python3 essais/essai.py target/debug/daikin2mqtt
```

`essai.py` vérifie, sans climatiseur ni broker, que les versions Rust et Python publient les mêmes messages et envoient
les mêmes commandes.

## Licence et crédits

GPL-3.0, voir [LICENSE](LICENSE). L'API locale n'est pas documentée par Daikin ; elle l'est par
[ael-code/daikin-control](https://github.com/ael-code/daikin-control). Autre projet du même nom, en Ada :
[SMerrony/daikin2mqtt](https://github.com/SMerrony/daikin2mqtt).
