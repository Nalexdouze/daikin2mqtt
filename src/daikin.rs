//! API locale des adaptateurs Daikin (BRP069A/B, BRP072A) : réponses `cle=valeur,cle=valeur…`,
//! commande = `set_control_info` avec l'état complet (pow, mode, stemp, shum, f_rate, f_dir).

use crate::http;
use crate::{avert, debug, erreur};
use serde_json::{Map, Value};

/// Réponse découpée pour les sujets d'état (`-` → null). None si une paire n'a pas exactement un `=`.
pub fn analyser_etat(texte: &str) -> Option<Map<String, Value>> {
    let mut m = Map::new();
    for item in texte.split(',') {
        let mut p = item.split('=');
        let (Some(k), Some(v), None) = (p.next(), p.next(), p.next()) else {
            avert!("Erreur de parsing de la réponse: {texte}");
            return None;
        };
        m.insert(k.to_string(), if v == "-" { Value::Null } else { Value::from(v) });
    }
    Some(m)
}

/// Réponse découpée telle quelle (valeurs brutes, `--` compris), pour la fusion d'une commande.
fn analyser_brut(texte: &str) -> Result<Map<String, Value>, String> {
    let mut m = Map::new();
    for item in texte.trim().split(',') {
        let mut p = item.split('=');
        let (Some(k), Some(v), None) = (p.next(), p.next(), p.next()) else {
            return Err(format!("réponse illisible : {texte}"));
        };
        m.insert(k.to_string(), Value::from(v));
    }
    Ok(m)
}

/// Lecture d'un point d'accès pour les sujets d'état (None et avertissement en cas d'échec).
pub fn lire_etat(ip: &str, chemin: &str) -> Option<Map<String, Value>> {
    let url = format!("http://{ip}{chemin}");
    match http::get(ip, chemin) {
        Ok((200, corps)) => analyser_etat(&corps),
        Ok((code, _)) => {
            avert!("Erreur HTTP {code} depuis {url}");
            None
        }
        Err(e) => {
            avert!("Erreur de connexion à {url}: {e}");
            None
        }
    }
}

/// `get_control_info` brut pour les commandes : Ok(map vide) si l'unité ne répond pas.
pub fn lire_controle(ip: &str) -> Result<Map<String, Value>, String> {
    let chemin = "/aircon/get_control_info";
    match http::get(ip, chemin) {
        Ok((200, corps)) => analyser_brut(&corps),
        Ok((code, _)) => {
            erreur!("Erreur HTTP {code} lors du get_control_info");
            Ok(Map::new())
        }
        Err(e) => {
            erreur!("Erreur de connexion à http://{ip}{chemin}: {e}");
            Ok(Map::new())
        }
    }
}

/// Texte d'une valeur JSON comme `str()` en Python (22 → "22", 22.5 → "22.5", true → "True").
pub fn texte_py(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Null => "None".into(),
        autre => autre.to_string(),
    }
}

fn vide(v: Option<&Value>) -> bool {
    matches!(v.and_then(Value::as_str), Some("--") | Some(""))
}

/// Commande complète à envoyer : état actuel (consigne et humidité sécurisées) + champs de la commande.
pub fn fusionner(etat: &mut Map<String, Value>, commande: &Map<String, Value>) -> Vec<(String, String)> {
    // Priorité au mode fourni dans la commande, sinon celui de l'état
    let mode = commande
        .get("mode")
        .map(texte_py)
        .unwrap_or_else(|| etat.get("mode").and_then(Value::as_str).unwrap_or("3").to_string());

    // Consigne à « -- » (ventilation, déshumidification) : celle mémorisée pour le mode (dt<mode>)
    if vide(etat.get("stemp")) {
        let repli = etat.get(&format!("dt{mode}")).cloned();
        if repli.as_ref().is_some_and(|r| !vide(Some(r)) && r.as_str().is_some()) {
            debug!("Valeur 'stemp' remplacée par fallback dt{mode} = {}", texte_py(repli.as_ref().unwrap()));
            etat.insert("stemp".into(), repli.unwrap());
        } else {
            avert!("Température de fallback indisponible pour mode {mode}, valeur 'stemp' non corrigée");
        }
    }
    if vide(etat.get("shum")) {
        etat.insert("shum".into(), Value::from("0"));
        debug!("Valeur 'shum' remplacée par défaut = 0");
    }

    let mut fusion: Vec<(String, String)> = [
        ("pow", "1"),
        ("mode", "3"),
        ("stemp", "22"),
        ("shum", "0"),
        ("f_rate", "A"),
        ("f_dir", "0"),
    ]
    .iter()
    .map(|(k, defaut)| (k.to_string(), etat.get(*k).map(texte_py).unwrap_or_else(|| defaut.to_string())))
    .collect();
    for (k, v) in commande {
        let v = texte_py(v);
        match fusion.iter_mut().find(|(c, _)| c == k) {
            Some(existant) => existant.1 = v,
            None => fusion.push((k.clone(), v)),
        }
    }
    fusion
}

/// Envoie la commande complète à l'unité.
pub fn envoyer(ip: &str, fusion: &[(String, String)]) {
    let requete: Vec<String> = fusion.iter().map(|(k, v)| format!("{}={}", http::encoder(k), http::encoder(v))).collect();
    let chemin = format!("/aircon/set_control_info?{}", requete.join("&"));
    match http::get(ip, &chemin) {
        Ok((200, corps)) => debug!("Commande envoyée avec succès: {fusion:?} ({})", corps.trim()),
        Ok((code, _)) => erreur!("Erreur HTTP {code} lors de l'envoi de la commande"),
        Err(e) => erreur!("Erreur de connexion à http://{ip}/aircon/set_control_info: {e}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn analyse() {
        let m = analyser_etat("ret=OK,htemp=21.5,hhum=-,otemp=--").unwrap();
        assert_eq!(m["hhum"], Value::Null);
        assert_eq!(m["otemp"], "--");
        assert!(analyser_etat("ret=OK,bad").is_none());
        assert!(analyser_etat("ret=OK,a=b=c").is_none());
    }

    #[test]
    fn fusion_et_repli() {
        let mut etat = analyser_brut("ret=OK,pow=1,mode=6,stemp=--,shum=--,dt4=21.0,f_rate=A,f_dir=0").unwrap();
        let cmd = json!({"pow": "1", "mode": 4, "f_rate": "B", "extra": true});
        let f = fusionner(&mut etat, cmd.as_object().unwrap());
        assert_eq!(
            f,
            [("pow", "1"), ("mode", "4"), ("stemp", "21.0"), ("shum", "0"), ("f_rate", "B"), ("f_dir", "0"), ("extra", "True")]
                .map(|(a, b)| (a.to_string(), b.to_string()))
        );
    }
}
