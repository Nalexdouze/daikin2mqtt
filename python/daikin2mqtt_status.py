import json
import time
import signal
import sys
import paho.mqtt.client as mqtt
import requests
import logging

# Chargement du fichier de configuration JSON
def load_config():
    with open('./config.json', 'r') as f:
        config = json.load(f)
    return config

def save_config(config):
    with open('./config.json', 'w') as f:
        json.dump(config, f, indent=2)

config = load_config()

# Configuration
LOG_LEVEL = config.get("log_level", "INFO").upper()

# Conf -> DAIKIN
INVERTERS = config["inverters"]
STATUS_PERIOD = config["daikin"]["status_period"]
BASIC_INFO_PERIOD = config["daikin"].get("basic_info_period", 3600)

## Conf -> MQTT
MQTT_BROKER = config["mqtt"]["broker"]
MQTT_PORT = config["mqtt"]["port"]
MQTT_USERNAME = config["mqtt"].get("username")
MQTT_PASSWORD = config["mqtt"].get("password")
MQTT_PREFIX = config["mqtt"]["prefix_topic"]

## Conf -> Home Assistant MQTT Discovery
HA_DISCOVERY_PREFIX = config.get("homeassistant", {}).get("discovery_prefix", "homeassistant")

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
logger = logging.getLogger("Daikin2MQTT_status")

# Initialisation MQTT
mqtt_client = None
def init_mqtt():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    client.on_connect = on_connect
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
    else:
        logger.error(f"Erreur de connexion MQTT : {reason_code}")

# --- Home Assistant MQTT Discovery -----------------------------------------
# Une climatisation (climate) par unité + capteurs de diagnostic (temp.
# extérieure, humidité intérieure). L'entité climate pilote directement
# daikin2mqtt_cmd.py via de nouveaux topics dédiés (mode/set, temperature/set,
# fan_mode/set), en plus du topic générique "<ssid>/command" déjà existant.
def publish_ha_discovery(client, inverter):
    ssid = inverter["ssid"]
    friendly_name = inverter["friendly_name"]
    device = {
        "identifiers": [f"daikin2mqtt_{ssid}"],
        "name": friendly_name,
        "manufacturer": "Daikin",
        "model": "Climatiseur (adaptateur Wi-Fi)",
    }
    control_topic = f"{MQTT_PREFIX}/{ssid}/control"
    sensor_topic = f"{MQTT_PREFIX}/{ssid}/sensor"

    climate = {
        "name": None,
        "unique_id": f"daikin2mqtt_{ssid}_climate",
        "device": device,
        "modes": ["off", "auto", "cool", "dry", "heat", "fan_only"],
        "mode_state_topic": control_topic,
        "mode_state_template": (
            "{% if value_json.pow == '0' %}off"
            "{% else %}{{ {'0': 'auto', '2': 'dry', '3': 'cool', '4': 'heat', '6': 'fan_only'}"
            ".get(value_json.mode, 'auto') }}{% endif %}"
        ),
        "mode_command_topic": f"{MQTT_PREFIX}/{ssid}/mode/set",
        "temperature_state_topic": control_topic,
        "temperature_state_template": (
            "{% if value_json.stemp not in ['-', '--', None] %}{{ value_json.stemp }}{% endif %}"
        ),
        "temperature_command_topic": f"{MQTT_PREFIX}/{ssid}/temperature/set",
        "current_temperature_topic": sensor_topic,
        "current_temperature_template": (
            "{% if value_json.htemp not in ['-', '--', None] %}{{ value_json.htemp }}{% endif %}"
        ),
        "fan_modes": ["auto", "silent", "1", "2", "3", "4", "5"],
        "fan_mode_state_topic": control_topic,
        "fan_mode_state_template": (
            "{{ {'A': 'auto', 'B': 'silent', '3': '1', '4': '2', '5': '3', '6': '4', '7': '5'}"
            ".get(value_json.f_rate, 'auto') }}"
        ),
        "fan_mode_command_topic": f"{MQTT_PREFIX}/{ssid}/fan_mode/set",
        "min_temp": 18,
        "max_temp": 32,
        "temp_step": 0.5,
        "precision": 0.5,
    }
    client.publish(f"{HA_DISCOVERY_PREFIX}/climate/daikin2mqtt_{ssid}/config", json.dumps(climate), retain=True)

    diagnostic_sensors = [
        ("outdoor_temp", "Température extérieure", "otemp", "°C", "temperature"),
        ("indoor_humidity", "Humidité intérieure", "hhum", "%", "humidity"),
    ]
    for key, name, json_key, unit, device_class in diagnostic_sensors:
        sensor = {
            "name": name,
            "unique_id": f"daikin2mqtt_{ssid}_{key}",
            "device": device,
            "state_topic": sensor_topic,
            "value_template": (
                f"{{% if value_json.{json_key} not in ['-', '--', None] %}}"
                f"{{{{ value_json.{json_key} }}}}{{% endif %}}"
            ),
            "unit_of_measurement": unit,
            "device_class": device_class,
            "state_class": "measurement",
            "entity_category": "diagnostic",
        }
        client.publish(f"{HA_DISCOVERY_PREFIX}/sensor/daikin2mqtt_{ssid}_{key}/config", json.dumps(sensor), retain=True)

    logger.info(f"Annonce Home Assistant publiée pour {friendly_name} ({ssid})")

def parse_daikin_response(response_text):
    """Convertit la réponse Daikin en dictionnaire Python"""
    try:
        data = {}
        for item in response_text.split(","):
            key, value = item.split("=")
            data[key] = value if value != "-" else None  # Remplace "-" par None
        return data
    except ValueError:
        logging.warning(f"Erreur de parsing de la réponse: {response_text}")
        return None

def fetch_daikin_data(ip, endpoint):
    """Récupère les données depuis une URL spécifique"""
    url = f"http://{ip}{endpoint}"
    try:
        response = requests.get(url, timeout=5)
        if response.status_code == 200:
            return parse_daikin_response(response.text)
        else:
            logging.warning(f"Erreur HTTP {response.status_code} depuis {url}")
            return None
    except requests.RequestException as e:
        logging.warning(f"Erreur de connexion à {url}: {e}")
        return None

def main():
    global mqtt_client
    mqtt_client = init_mqtt()
    logger.info("Démarrage du daemon Daikin2MQTT_status")

    last_basic_info_times = {}  # Stocke les derniers temps de requête pour chaque unité
    modified = False

    # Enrichir les SSID manquants
    for inverter in INVERTERS:
        if not inverter.get("ssid"):
            basic_info = fetch_daikin_data(inverter["ip_addr"], "/common/basic_info")
            if basic_info:
                inverter["ssid"] = basic_info.get("ssid", inverter["friendly_name"])
                logger.info(f"Ajout du SSID '{inverter['ssid']}' pour {inverter['friendly_name']}")
                modified = True

    if modified:
        save_config(config)
        logger.info("config.json mis à jour avec les SSID.")

    for inverter in INVERTERS:
        publish_ha_discovery(mqtt_client, inverter)

    while True:
        current_time = time.time()

        for inverter in INVERTERS:
            friendly_name = inverter["friendly_name"]
            ip = inverter["ip_addr"]
            ssid = inverter["ssid"]

            # Vérifie si cette unité doit interroger `basic_info`
            last_query = last_basic_info_times.get(ip, 0)
            if current_time - last_query > BASIC_INFO_PERIOD:
                basic_info = fetch_daikin_data(ip, "/common/basic_info")
                if basic_info:
                    topic = f"{MQTT_PREFIX}/{ssid}/basic"
                    publish(mqtt_client, topic, basic_info, retain=True)
                    topic = f"{MQTT_PREFIX}/{ssid}/friendly_name"
                    publish(mqtt_client, topic, friendly_name, retain=True)

            # Interroge les capteurs en continu
            sensor_data = fetch_daikin_data(ip, "/aircon/get_sensor_info")
            if sensor_data:
                topic = f"{MQTT_PREFIX}/{ssid}/sensor"
                publish(mqtt_client, topic, sensor_data)

            # Interroge le contrôle en continu
            control_data = fetch_daikin_data(ip, "/aircon/get_control_info")
            if control_data:
                topic = f"{MQTT_PREFIX}/{ssid}/control"
                publish(mqtt_client, topic, control_data)

            # Interroge les durée de fonctionnement en continu
            week_power = fetch_daikin_data(ip, "/aircon/get_week_power")
            if week_power:
                topic = f"{MQTT_PREFIX}/{ssid}/week_power"
                publish(mqtt_client, topic, week_power)
                last_basic_info_times[ip] = current_time

        time.sleep(STATUS_PERIOD)

    client.disconnect()

# Gestion des signaux pour arrêter proprement le daemon
def signal_handler(sig, frame):
    logger.info("Arrêt du daemon Daikin2MQTT_status")
    mqtt_client.loop_stop()
    mqtt_client.disconnect()
    sys.exit(0)

if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    main()
