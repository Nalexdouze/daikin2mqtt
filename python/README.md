# Version Python

Même `config.json`, mêmes messages et mêmes commandes que la version Rust (vérifié par `../essais/essai.py`), mais en
deux programmes : `daikin2mqtt_status.py` publie l'état, `daikin2mqtt_cmd.py` applique les commandes.

N'utilise pas les deux versions en même temps. Avec Docker, depuis ce dossier, une fois `../config.json` créé :

```bash
docker compose up -d --build
```

Si des `ssid` étaient vides, attends que `daikin2mqtt_status` les ait enregistrés dans `config.json`, puis relance
l'autre programme, qui ne lit ce fichier qu'au démarrage :

```bash
docker compose restart daikin2mqtt_cmd
```

Sans Docker, depuis le dossier qui contient `config.json`, dans deux terminaux :

```bash
pip install -r python/requirements.txt
python3 python/daikin2mqtt_status.py
python3 python/daikin2mqtt_cmd.py
```
