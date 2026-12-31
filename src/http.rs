//! Client HTTP/1.1 minimal (GET seulement) pour l'API locale des adaptateurs Daikin :
//! réponses courtes en texte, sans HTTPS. Connexion fermée après chaque requête.

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::Duration;

const DELAI: Duration = Duration::from_secs(5);

/// GET `http://<hote>[:port]<chemin>` ; rend (code HTTP, corps).
pub fn get(hote: &str, chemin: &str) -> Result<(u16, String), String> {
    let avec_port = if hote.contains(':') { hote.to_string() } else { format!("{hote}:80") };
    let adresses: Vec<_> = avec_port.to_socket_addrs().map_err(|e| format!("{hote} : {e}"))?.collect();
    let adresse = adresses.first().ok_or_else(|| format!("{hote} : adresse introuvable"))?;
    let mut flux = TcpStream::connect_timeout(adresse, DELAI).map_err(|e| e.to_string())?;
    flux.set_read_timeout(Some(DELAI)).ok();
    flux.set_write_timeout(Some(DELAI)).ok();
    let requete = format!("GET {chemin} HTTP/1.1\r\nHost: {hote}\r\nAccept: */*\r\nConnection: close\r\n\r\n");
    flux.write_all(requete.as_bytes()).map_err(|e| e.to_string())?;

    let mut brut = Vec::new();
    // Certains adaptateurs coupent la connexion sans fermeture propre : on garde ce qui a été reçu
    if let Err(e) = flux.read_to_end(&mut brut) {
        if brut.is_empty() {
            return Err(e.to_string());
        }
    }
    let fin_entetes = brut
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .ok_or_else(|| "réponse HTTP incomplète".to_string())?;
    let entetes = String::from_utf8_lossy(&brut[..fin_entetes]).to_string();
    let mut corps = brut[fin_entetes + 4..].to_vec();
    let code = entetes
        .split_whitespace()
        .nth(1)
        .and_then(|c| c.parse::<u16>().ok())
        .ok_or_else(|| format!("ligne d'état HTTP illisible : {}", entetes.lines().next().unwrap_or("")))?;
    let entete = |nom: &str| {
        entetes.lines().find_map(|l| {
            let (k, v) = l.split_once(':')?;
            k.trim().eq_ignore_ascii_case(nom).then(|| v.trim().to_ascii_lowercase())
        })
    };
    if entete("transfer-encoding").is_some_and(|t| t.contains("chunked")) {
        corps = dechunker(&corps);
    } else if let Some(n) = entete("content-length").and_then(|n| n.parse::<usize>().ok()) {
        corps.truncate(n);
    }
    Ok((code, String::from_utf8_lossy(&corps).into_owned()))
}

fn dechunker(b: &[u8]) -> Vec<u8> {
    let mut sortie = Vec::new();
    let mut i = 0;
    while let Some(p) = b[i..].windows(2).position(|w| w == b"\r\n") {
        let taille = String::from_utf8_lossy(&b[i..i + p]);
        let Ok(n) = usize::from_str_radix(taille.split(';').next().unwrap_or("").trim(), 16) else { break };
        i += p + 2;
        if n == 0 || i + n > b.len() {
            break;
        }
        sortie.extend_from_slice(&b[i..i + n]);
        i += n + 2;
        if i >= b.len() {
            break;
        }
    }
    sortie
}

/// Encodage d'une valeur de requête comme `requests` (urlencode / quote_plus).
pub fn encoder(v: &str) -> String {
    let mut s = String::new();
    for b in v.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => s.push(b as char),
            b' ' => s.push('+'),
            _ => s.push_str(&format!("%{b:02X}")),
        }
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunked_et_encodage() {
        assert_eq!(dechunker(b"4\r\nret=\r\n2\r\nOK\r\n0\r\n\r\n"), b"ret=OK");
        assert_eq!(encoder("22.5"), "22.5");
        assert_eq!(encoder("a b/é"), "a+b%2F%C3%A9");
    }
}
