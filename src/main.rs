//! daikin2mqtt — climatiseurs Daikin (API HTTP locale des adaptateurs Wi-Fi BRP069A/B et BRP072A) en MQTT,
//! avec les annonces Home Assistant. Réunit les anciens daikin2mqtt_status et daikin2mqtt_cmd.
//! `daikin2mqtt [config.json]`
//!
//! Commandes :
//!   `<prefix>/<ssid>/command`          {"pow": "1", "mode": "4", "stemp": "21.0", "f_rate": "A"} (champs Daikin)
//!   `<prefix>/<ssid>/mode/set`         off | auto | cool | dry | heat | fan_only
//!   `<prefix>/<ssid>/temperature/set`  21.5
//!   `<prefix>/<ssid>/fan_mode/set`     auto | silent | 1 … 5

mod config;
mod daikin;
mod http;
mod journal;
mod mqtt;

use config::Unite;
use mqtt::{Mqtt, Recu};
use serde_json::{Map, Value, json};
use std::collections::HashMap;
use std::sync::mpsc::{RecvTimeoutError, channel};
use std::thread;
use std::time::{Duration, Instant};

fn main() {
    let chemin = std::env::args().nth(1).unwrap_or_else(|| "config.json".into());
    let cfg = config::charger(&chemin);
    journal::init(&cfg.log_level);
    info!("Démarrage du daemon Daikin2MQTT {}", env!("CARGO_PKG_VERSION"));

    // SSID manquants : lus dans basic_info puis enregistrés dans config.json
    let mut unites: Vec<(String, Unite)> = Vec::new();
    let mut decouverts = Vec::new();
    for u in &cfg.inverters {
        let ssid = match u.ssid.clone().filter(|s| !s.is_empty()) {
            Some(s) => Some(s),
            None => daikin::lire_etat(&u.ip_addr, "/common/basic_info").map(|b| {
                let s = b.get("ssid").and_then(Value::as_str).unwrap_or(&u.friendly_name).to_string();
                info!("Ajout du SSID '{s}' pour {}", u.friendly_name);
                decouverts.push((u.ip_addr.clone(), s.clone()));
                s
            }),
        };
        match ssid {
            Some(s) => unites.push((s, u.clone())),
            None => erreur!("SSID inconnu pour {} ({}) : unité ignorée jusqu'au redémarrage", u.friendly_name, u.ip_addr),
        }
    }
    if !decouverts.is_empty() {
        match config::enregistrer_ssid(&chemin, &decouverts) {
            Ok(()) => info!("config.json mis à jour avec les SSID."),
            Err(e) => avert!("config.json non mis à jour : {e}"),
        }
    }

    let (tx_recus, rx_recus) = channel::<Recu>();
    let annonces = unites.iter().map(|(s, u)| (s.clone(), u.friendly_name.clone())).collect();
    let mqtt = Mqtt::lancer(&cfg, annonces, tx_recus);

    // Commandes : un fil à part (une commande prend ~1 s), traitées une à une comme avant
    {
        let mqtt = mqtt.clone();
        let unites = unites.clone();
        thread::Builder::new()
            .name("commandes".into())
            .spawn(move || {
                for (ssid, suffixe, charge) in rx_recus {
                    if let Err(e) = traiter(&mqtt, &unites, &ssid, &suffixe, &charge) {
                        erreur!("Erreur de traitement du message MQTT: {e}");
                    }
                }
            })
            .expect("fil des commandes");
    }

    let (tx_fin, rx_fin) = channel::<()>();
    if let Err(e) = ctrlc::set_handler(move || {
        let _ = tx_fin.send(());
    }) {
        avert!("Gestionnaire de signaux non installé : {e}");
    }

    let periode = Duration::from_secs_f64(cfg.daikin.status_period.max(1.0));
    let periode_basic = Duration::from_secs_f64(cfg.daikin.basic_info_period.max(0.0));
    let mut derniers_basic: HashMap<String, Instant> = HashMap::new();
    // Laisse le temps à la première connexion MQTT avant la première lecture
    thread::sleep(Duration::from_millis(500));
    loop {
        let maintenant = Instant::now();
        for (ssid, u) in &unites {
            let ip = &u.ip_addr;
            let base = format!("{}/{ssid}", mqtt.prefixe);
            if derniers_basic.get(ip).is_none_or(|d| maintenant.duration_since(*d) > periode_basic) {
                if let Some(b) = daikin::lire_etat(ip, "/common/basic_info") {
                    mqtt.publier(&format!("{base}/basic"), &Value::Object(b), true);
                    mqtt.publier(&format!("{base}/friendly_name"), &json!(u.friendly_name), true);
                }
            }
            if let Some(s) = daikin::lire_etat(ip, "/aircon/get_sensor_info") {
                mqtt.publier(&format!("{base}/sensor"), &Value::Object(s), false);
            }
            if let Some(c) = daikin::lire_etat(ip, "/aircon/get_control_info") {
                mqtt.publier(&format!("{base}/control"), &Value::Object(c), false);
            }
            if let Some(w) = daikin::lire_etat(ip, "/aircon/get_week_power") {
                mqtt.publier(&format!("{base}/week_power"), &Value::Object(w), false);
                // Comme la version Python : basic_info relu une heure après la dernière lecture complète
                derniers_basic.insert(ip.clone(), maintenant);
            }
        }
        match rx_fin.recv_timeout(periode.saturating_sub(maintenant.elapsed())) {
            Ok(()) | Err(RecvTimeoutError::Disconnected) => break,
            Err(RecvTimeoutError::Timeout) => {}
        }
    }
    info!("Arrêt du daemon Daikin2MQTT");
    mqtt.arreter();
}

const MODES_HA: [(&str, &str); 5] = [("auto", "0"), ("dry", "2"), ("cool", "3"), ("heat", "4"), ("fan_only", "6")];
const VENTILOS_HA: [(&str, &str); 7] =
    [("auto", "A"), ("silent", "B"), ("1", "3"), ("2", "4"), ("3", "5"), ("4", "6"), ("5", "7")];

fn table(t: &[(&str, &str)], cle: &str) -> Option<String> {
    t.iter().find(|(k, _)| *k == cle).map(|(_, v)| v.to_string())
}

/// Nombre écrit comme `str(float(x))` en Python : 22 → "22.0", 22.5 → "22.5".
fn flottant_py(f: f64) -> String {
    let s = format!("{f}");
    if f.is_finite() && !s.contains('.') && !s.contains('e') { format!("{s}.0") } else { s }
}

fn traiter(mqtt: &Mqtt, unites: &[(String, Unite)], ssid: &str, suffixe: &str, charge: &str) -> Result<(), String> {
    let objet = |v: Value| -> Map<String, Value> { v.as_object().cloned().unwrap_or_default() };
    let commande = match suffixe {
        "command" => match serde_json::from_str::<Value>(charge).map_err(|e| e.to_string())? {
            Value::Object(m) => m,
            autre => return Err(format!("commande JSON attendue sous forme d'objet : {autre}")),
        },
        "mode/set" => {
            if charge == "off" {
                objet(json!({"pow": "0"}))
            } else if let Some(m) = table(&MODES_HA, charge) {
                objet(json!({"pow": "1", "mode": m}))
            } else {
                erreur!("Mode Home Assistant inconnu pour {ssid}: {charge}");
                return Ok(());
            }
        }
        "temperature/set" => {
            let t: f64 = charge.parse().map_err(|_| format!("could not convert string to float: '{charge}'"))?;
            objet(json!({"stemp": flottant_py(t)}))
        }
        "fan_mode/set" => match table(&VENTILOS_HA, charge) {
            Some(f) => objet(json!({"f_rate": f})),
            None => {
                erreur!("Mode ventilateur Home Assistant inconnu pour {ssid}: {charge}");
                return Ok(());
            }
        },
        _ => return Ok(()),
    };
    appliquer(mqtt, unites, ssid, &commande)
}

/// Applique une commande (champs Daikin) en la fusionnant avec l'état actuel de l'unité,
/// puis republie l'état réel une seconde plus tard.
fn appliquer(mqtt: &Mqtt, unites: &[(String, Unite)], ssid: &str, commande: &Map<String, Value>) -> Result<(), String> {
    let Some((_, u)) = unites.iter().find(|(s, _)| s == ssid) else {
        erreur!("L'unité avec SSID '{ssid}' non trouvée dans la configuration");
        return Ok(());
    };
    let mut etat = daikin::lire_controle(&u.ip_addr)?;
    if etat.is_empty() {
        erreur!("Impossible de récupérer l'état actuel de l'unité {ssid}");
        return Ok(());
    }
    let fusion = daikin::fusionner(&mut etat, commande);
    debug!("Commande complète envoyée à {ssid}: {fusion:?}");
    daikin::envoyer(&u.ip_addr, &fusion);

    // Petite pause pour laisser l'unité appliquer la commande, puis lecture de son état réel
    thread::sleep(Duration::from_secs(1));
    let nouvel = daikin::lire_controle(&u.ip_addr)?;
    if nouvel.is_empty() {
        avert!("Échec de récupération du nouvel état de l’unité {ssid}");
    } else {
        mqtt.publier(&format!("{}/{ssid}/control", mqtt.prefixe), &Value::Object(nouvel), false);
    }
    Ok(())
}
