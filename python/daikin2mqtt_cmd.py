import asyncio
import json
import logging
import paho.mqtt.client as mqtt
import requests
import signal
import sys
import time

# Chargement du fichier de configuration JSON
def load_config():
    with open('./config.json', 'r') as f:
        config = json.load(f)
    return config

config = load_config()

# Configuration
LOG_LEVEL = config.get("log_level", "INFO").upper()

# Conf -> DAIKIN
INVERTERS = config["inverters"]

## Conf -> MQTT
MQTT_BROKER = config["mqtt"]["broker"]
MQTT_PORT = config["mqtt"]["port"]
MQTT_USERNAME = config["mqtt"].get("username")
MQTT_PASSWORD = config["mqtt"].get("password")
MQTT_PREFIX = config["mqtt"]["prefix_topic"]

# Configuration du logger
# Le driver Docker journald classe tout ce qui sort sur stderr en "Erreur" :
# DEBUG/INFO -> stdout, WARNING et plus -> stderr
_log_out = logging.StreamHandler(sys.stdout)
_log_out.addFilter(lambda record: record.levelno < logging.WARNING)
_log_err = logging.StreamHandler(sys.stderr)
_log_err.setLevel(logging.WARNING)
logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.INFO),
                    format='%(asctime)s - %(levelname)s - %(message)s',
                    handlers=[_log_out, _log_err])
logger = logging.getLogger("Daikin2MQTT Command")

# Initialisation MQTT
mqtt_client = None
def init_mqtt():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(MQTT_BROKER, MQTT_PORT, 60)
    client.loop_start()
    return client

# Publication MQTT
def publish(client, topic, payload, retain=False):
    client.publish(topic, json.dumps(payload), retain=retain)
    logger.debug(f"Publié: {topic} -> {payload}")

# Fonction appelée en cas de connexion au broker MQTT
def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        logger.info("Connecté au broker MQTT")
        topic = f"{MQTT_PREFIX}/+/command"  # Topic pour recevoir les commandes
        client.subscribe(topic)
        logger.info(f"Souscription au topic de commande : {topic}")
        # Topics dédiés pour l'entité climate Home Assistant (MQTT Discovery)
        for suffix in ("mode/set", "temperature/set", "fan_mode/set"):
            ha_topic = f"{MQTT_PREFIX}/+/{suffix}"
            client.subscribe(ha_topic)
            logger.info(f"Souscription au topic de commande Home Assistant : {ha_topic}")
    else:
        logger.error(f"Erreur de connexion MQTT : {reason_code}")

# Traduction mode Home Assistant -> mode Daikin (voir daikin2mqtt_status.py
# pour la table inverse utilisée dans l'annonce Home Assistant)
HA_MODE_TO_DAIKIN = {"auto": "0", "dry": "2", "cool": "3", "heat": "4", "fan_only": "6"}
HA_FAN_TO_DAIKIN = {"auto": "A", "silent": "B", "1": "3", "2": "4", "3": "5", "4": "6", "5": "7"}

# Fonction pour lire les status de l'unité Daikin
def get_control_info(ip):
    try:
        url = f"http://{ip}/aircon/get_control_info"
        response = requests.get(url, timeout=5)
        if response.status_code == 200:
            data = dict(x.split('=') for x in response.text.strip().split(','))
            return data
        else:
            logger.error(f"Erreur HTTP {response.status_code} lors du get_control_info")
    except requests.RequestException as e:
        logger.error(f"Erreur de connexion à {url}: {e}")
    return {}

# Fonction pour envoyer les commandes à l'unité Daikin
def send_control_command(ip, command):
    url = f"http://{ip}/aircon/set_control_info"
    try:
        response = requests.get(url, params=command, timeout=5)
        if response.status_code == 200:
            logger.debug(f"Commande envoyée avec succès: {command}")
        else:
            logger.error(f"Erreur HTTP {response.status_code} lors de l'envoi de la commande")
    except requests.RequestException as e:
        logger.error(f"Erreur de connexion à {url}: {e}")

# Applique une commande (dict de champs Daikin, ex. {"mode": "3", "stemp": "22"})
# à une unité identifiée par son SSID, en fusionnant avec l'état actuel.
# Utilisé à la fois par le topic générique "<ssid>/command" et par les topics
# dédiés à l'entité climate Home Assistant (mode/set, temperature/set, fan_mode/set).
def apply_command(client, ssid, command):
    inverter = next((inv for inv in INVERTERS if inv["ssid"] == ssid), None)

    if not inverter:
        logger.error(f"L'unité avec SSID '{ssid}' non trouvée dans la configuration")
        return

    ip = inverter["ip_addr"]
    current_state = get_control_info(ip)

    if not current_state:
        logger.error(f"Impossible de récupérer l'état actuel de l'unité {ssid}")
        return

    # Priorité au mode fourni dans la commande, sinon celui du state
    mode = str(command.get("mode", current_state.get("mode", "3")))

    # Sécurisation température
    if current_state.get("stemp") in ("--", ""):
        fallback_stemp = current_state.get(f"dt{mode}")
        if fallback_stemp and fallback_stemp not in ("--", ""):
            current_state["stemp"] = fallback_stemp
            logger.debug(f"Valeur 'stemp' remplacée par fallback dt{mode} = {fallback_stemp}")
        else:
            logger.warning(f"Température de fallback indisponible pour mode {mode}, valeur 'stemp' non corrigée")

    # Sécurisation humidité
    if current_state.get("shum") in ("--", ""):
        current_state["shum"] = "0"
        logger.debug(f"Valeur 'shum' remplacée par défaut = 0")

    # Fusion des états
    merged_command = {
        "pow": current_state.get("pow", "1"),
        "mode": current_state.get("mode", "3"),
        "stemp": current_state.get("stemp", "22"),
        "shum": current_state.get("shum", "0"),
        "f_rate": current_state.get("f_rate", "A"),
        "f_dir": current_state.get("f_dir", "0")
    }

    # Mise à jour des champs fournis dans la commande MQTT
    for key, value in command.items():
        merged_command[key] = str(value)

    logger.debug(f"Commande complète envoyée à {ssid}: {merged_command}")
    send_control_command(ip, merged_command)

    # Petite pause pour laisser l'unité appliquer la commande
    time.sleep(1)

    # Lecture du nouvel état réel de l'unité
    control_data = get_control_info(ip)
    if control_data:
        publish(client, f"{MQTT_PREFIX}/{ssid}/control", control_data)
    else:
        logger.warning(f"Échec de récupération du nouvel état de l’unité {ssid}")

# Fonction pour traiter les messages MQTT
def on_message(client, userdata, msg):
    try:
        topic_parts = msg.topic.split("/")
        ssid = topic_parts[1]
        suffix = "/".join(topic_parts[2:])
        payload = msg.payload.decode().strip()

        if suffix == "command":
            apply_command(client, ssid, json.loads(payload))

        elif suffix == "mode/set":
            # Payload Home Assistant : "off"/"auto"/"cool"/"dry"/"heat"/"fan_only"
            if payload == "off":
                apply_command(client, ssid, {"pow": "0"})
            elif payload in HA_MODE_TO_DAIKIN:
                apply_command(client, ssid, {"pow": "1", "mode": HA_MODE_TO_DAIKIN[payload]})
            else:
                logger.error(f"Mode Home Assistant inconnu pour {ssid}: {payload}")

        elif suffix == "temperature/set":
            apply_command(client, ssid, {"stemp": str(float(payload))})

        elif suffix == "fan_mode/set":
            # Payload Home Assistant : "auto"/"silent"/"1".."5"
            if payload in HA_FAN_TO_DAIKIN:
                apply_command(client, ssid, {"f_rate": HA_FAN_TO_DAIKIN[payload]})
            else:
                logger.error(f"Mode ventilateur Home Assistant inconnu pour {ssid}: {payload}")

    except Exception as e:
        logger.error(f"Erreur de traitement du message MQTT: {e}")

# Signal handler
running = True

def signal_handler(sig, frame):
    global running
    logger.info("Arrêt du daemon Daikin2MQTT Command")
    running = False

# Boucle principale async
async def main_loop():
    global mqtt_client
    mqtt_client = init_mqtt()
    logger.info("Démarrage du daemon Daikin2MQTT Command")

    while running:
        await asyncio.sleep(1)
    mqtt_client.loop_stop()
    mqtt_client.disconnect()

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(main_loop())
    finally:
        loop.close()
