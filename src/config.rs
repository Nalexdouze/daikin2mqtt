//! Lecture de config.json : mêmes clés que la version Python.

use serde::Deserialize;

#[derive(Deserialize, Clone, Default)]
#[serde(default)]
pub struct Config {
    pub log_level: String,
    pub mqtt: Mqtt,
    pub daikin: Daikin,
    pub inverters: Vec<Unite>,
    pub homeassistant: HomeAssistant,
}

#[derive(Deserialize, Clone)]
#[serde(default)]
pub struct Mqtt {
    pub prefix_topic: String,
    pub broker: String,
    pub port: u16,
    pub username: Option<String>,
    pub password: Option<String>,
}

#[derive(Deserialize, Clone)]
#[serde(default)]
pub struct Daikin {
    /// Période de lecture de l'état (s)
    pub status_period: f64,
    /// Période de lecture de `basic_info` (s)
    pub basic_info_period: f64,
}

#[derive(Deserialize, Clone, Default)]
#[serde(default)]
pub struct Unite {
    /// Adresse IP (ou `ip:port`, pour les essais)
    pub ip_addr: String,
    pub friendly_name: String,
    /// SSID de l'adaptateur (identifiant dans les sujets) ; lu dans `basic_info` s'il manque
    pub ssid: Option<String>,
}

#[derive(Deserialize, Clone)]
#[serde(default)]
pub struct HomeAssistant {
    pub discovery_prefix: String,
}

impl Default for Mqtt {
    fn default() -> Self {
        Mqtt { prefix_topic: "daikin".into(), broker: "localhost".into(), port: 1883, username: None, password: None }
    }
}

impl Default for Daikin {
    fn default() -> Self {
        Daikin { status_period: 300.0, basic_info_period: 3600.0 }
    }
}

impl Default for HomeAssistant {
    fn default() -> Self {
        HomeAssistant { discovery_prefix: "homeassistant".into() }
    }
}

pub fn charger(chemin: &str) -> Config {
    let txt = std::fs::read_to_string(chemin).unwrap_or_else(|e| {
        eprintln!("{chemin} introuvable ({e}) : arrêt");
        std::process::exit(1);
    });
    let mut c: Config = serde_json::from_str(&txt).unwrap_or_else(|e| {
        eprintln!("{chemin} illisible ({e}) : arrêt");
        std::process::exit(1);
    });
    if c.log_level.is_empty() {
        c.log_level = "INFO".into();
    }
    c
}

/// Enregistre les SSID découverts dans config.json (le reste du fichier est conservé tel quel).
pub fn enregistrer_ssid(chemin: &str, ssids: &[(String, String)]) -> Result<(), String> {
    let txt = std::fs::read_to_string(chemin).map_err(|e| e.to_string())?;
    let mut v: serde_json::Value = serde_json::from_str(&txt).map_err(|e| e.to_string())?;
    if let Some(unites) = v.get_mut("inverters").and_then(|u| u.as_array_mut()) {
        for u in unites.iter_mut() {
            let ip = u.get("ip_addr").and_then(|i| i.as_str()).unwrap_or("").to_string();
            if let Some((_, ssid)) = ssids.iter().find(|(i, _)| *i == ip) {
                u["ssid"] = serde_json::Value::from(ssid.as_str());
            }
        }
    }
    let texte = serde_json::to_string_pretty(&v).map_err(|e| e.to_string())?;
    // Écriture en place (fichier monté seul dans le conteneur : pas de renommage possible)
    std::fs::write(chemin, texte).map_err(|e| e.to_string())
}
