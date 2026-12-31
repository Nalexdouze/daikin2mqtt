//! MQTT : état sur `<prefix>/<ssid>/{basic,friendly_name,sensor,control,week_power}`, commandes sur
//! `<prefix>/<ssid>/command` (JSON de champs Daikin) et sur les sujets de l'entité climate de Home Assistant
//! (`mode/set`, `temperature/set`, `fan_mode/set`). Annonces HA à chaque connexion.

use crate::config::Config;
use crate::{avert, debug, info};
use rumqttc::{Client, Event, MqttOptions, Packet, QoS};
use serde_json::{Value, json};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Sender;
use std::thread;
use std::time::Duration;

/// Message de commande reçu : (ssid, suffixe du sujet, charge texte sans espaces autour)
pub type Recu = (String, String, String);

/// (ssid, nom) des unités annoncées
pub type Unites = Vec<(String, String)>;

#[derive(Clone)]
pub struct Mqtt {
    client: Client,
    connecte: Arc<AtomicBool>,
    pub prefixe: String,
}

impl Mqtt {
    pub fn lancer(cfg: &Config, unites: Unites, recus: Sender<Recu>) -> Mqtt {
        let prefixe = cfg.mqtt.prefix_topic.trim_end_matches('/').to_string();
        let id = format!("daikin2mqtt-{}", std::process::id());
        let mut opts = MqttOptions::new(id, cfg.mqtt.broker.clone(), cfg.mqtt.port);
        opts.set_keep_alive(Duration::from_secs(60));
        if let Some(u) = cfg.mqtt.username.as_deref().filter(|u| !u.is_empty()) {
            opts.set_credentials(u, cfg.mqtt.password.clone().unwrap_or_default());
        }
        let (client, mut connexion) = Client::new(opts, 64);
        let m = Mqtt { client, connecte: Arc::new(AtomicBool::new(false)), prefixe };

        let moi = m.clone();
        let decouverte = cfg.homeassistant.discovery_prefix.clone();
        let broker = format!("{}:{}", cfg.mqtt.broker, cfg.mqtt.port);
        thread::Builder::new()
            .name("mqtt".into())
            .spawn(move || {
                let debut = format!("{}/", moi.prefixe);
                let mut en_erreur = false;
                for ev in connexion.iter() {
                    match ev {
                        Ok(Event::Incoming(Packet::ConnAck(_))) => {
                            info!("Connecté au broker MQTT {broker}");
                            en_erreur = false;
                            moi.connecte.store(true, Ordering::SeqCst);
                            for suffixe in ["command", "mode/set", "temperature/set", "fan_mode/set"] {
                                let sujet = format!("{}/+/{suffixe}", moi.prefixe);
                                let _ = moi.client.try_subscribe(&sujet, QoS::AtMostOnce);
                                info!("Souscription au topic de commande : {sujet}");
                            }
                            for (ssid, nom) in &unites {
                                for (sujet, charge) in annonces_ha(&moi.prefixe, &decouverte, ssid, nom) {
                                    let _ = moi.client.try_publish(sujet, QoS::AtLeastOnce, true, charge.to_string());
                                }
                                info!("Annonce Home Assistant publiée pour {nom} ({ssid})");
                            }
                        }
                        Ok(Event::Incoming(Packet::Publish(p))) => {
                            let Some(reste) = p.topic.strip_prefix(&debut) else { continue };
                            let Some((ssid, suffixe)) = reste.split_once('/') else { continue };
                            let charge = String::from_utf8_lossy(&p.payload).trim().to_string();
                            let _ = recus.send((ssid.to_string(), suffixe.to_string(), charge));
                        }
                        Ok(_) => {}
                        Err(e) => {
                            moi.connecte.store(false, Ordering::SeqCst);
                            if !en_erreur {
                                avert!("MQTT : {e} (reconnexion automatique)");
                                en_erreur = true;
                            }
                            thread::sleep(Duration::from_secs(5));
                        }
                    }
                }
            })
            .expect("fil MQTT");
        m
    }

    /// Rien n'est publié hors connexion : la file de rumqttc se remplirait.
    pub fn publier(&self, sujet: &str, charge: &Value, retenu: bool) {
        if !self.connecte.load(Ordering::SeqCst) {
            debug!("Hors connexion, non publié : {sujet}");
            return;
        }
        let texte = charge.to_string();
        debug!("Publié: {sujet} -> {texte}");
        let qos = if retenu { QoS::AtLeastOnce } else { QoS::AtMostOnce };
        let _ = self.client.try_publish(sujet, qos, retenu, texte);
    }

    pub fn arreter(&self) {
        let _ = self.client.try_disconnect();
        thread::sleep(Duration::from_millis(100));
    }
}

/// Annonces MQTT Discovery, identiques à la version Python : une climatisation + 2 capteurs de diagnostic.
pub fn annonces_ha(prefixe: &str, decouverte: &str, ssid: &str, nom: &str) -> Vec<(String, Value)> {
    let appareil = json!({
        "identifiers": [format!("daikin2mqtt_{ssid}")],
        "name": nom,
        "manufacturer": "Daikin",
        "model": "Climatiseur (adaptateur Wi-Fi)",
    });
    let controle = format!("{prefixe}/{ssid}/control");
    let capteurs = format!("{prefixe}/{ssid}/sensor");
    let mut sortie = vec![(
        format!("{decouverte}/climate/daikin2mqtt_{ssid}/config"),
        json!({
            "name": null,
            "unique_id": format!("daikin2mqtt_{ssid}_climate"),
            "device": appareil,
            "modes": ["off", "auto", "cool", "dry", "heat", "fan_only"],
            "mode_state_topic": controle,
            "mode_state_template": "{% if value_json.pow == '0' %}off{% else %}{{ {'0': 'auto', '2': 'dry', '3': 'cool', '4': 'heat', '6': 'fan_only'}.get(value_json.mode, 'auto') }}{% endif %}",
            "mode_command_topic": format!("{prefixe}/{ssid}/mode/set"),
            "temperature_state_topic": controle,
            "temperature_state_template": "{% if value_json.stemp not in ['-', '--', None] %}{{ value_json.stemp }}{% endif %}",
            "temperature_command_topic": format!("{prefixe}/{ssid}/temperature/set"),
            "current_temperature_topic": capteurs,
            "current_temperature_template": "{% if value_json.htemp not in ['-', '--', None] %}{{ value_json.htemp }}{% endif %}",
            "fan_modes": ["auto", "silent", "1", "2", "3", "4", "5"],
            "fan_mode_state_topic": controle,
            "fan_mode_state_template": "{{ {'A': 'auto', 'B': 'silent', '3': '1', '4': '2', '5': '3', '6': '4', '7': '5'}.get(value_json.f_rate, 'auto') }}",
            "fan_mode_command_topic": format!("{prefixe}/{ssid}/fan_mode/set"),
            "min_temp": 18,
            "max_temp": 32,
            "temp_step": 0.5,
            "precision": 0.5,
        }),
    )];
    for (cle, libelle, champ, unite, classe) in [
        ("outdoor_temp", "Température extérieure", "otemp", "°C", "temperature"),
        ("indoor_humidity", "Humidité intérieure", "hhum", "%", "humidity"),
    ] {
        sortie.push((
            format!("{decouverte}/sensor/daikin2mqtt_{ssid}_{cle}/config"),
            json!({
                "name": libelle,
                "unique_id": format!("daikin2mqtt_{ssid}_{cle}"),
                "device": appareil,
                "state_topic": capteurs,
                "value_template": format!("{{% if value_json.{champ} not in ['-', '--', None] %}}{{{{ value_json.{champ} }}}}{{% endif %}}"),
                "unit_of_measurement": unite,
                "device_class": classe,
                "state_class": "measurement",
                "entity_category": "diagnostic",
            }),
        ));
    }
    sortie
}
