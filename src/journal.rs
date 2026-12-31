//! Journal au même format que la version Python :
//! `2026-12-18 15:04:05,123 - INFO - message`, DEBUG/INFO sur stdout, WARNING+ sur stderr
//! (sinon journald classe tout en « Erreur »).

use std::io::Write;
use std::sync::atomic::{AtomicU8, Ordering};

static NIVEAU: AtomicU8 = AtomicU8::new(20);

pub fn init(niveau: &str) {
    let n = match niveau.to_uppercase().as_str() {
        "DEBUG" => 10,
        "WARNING" | "WARN" => 30,
        "ERROR" => 40,
        _ => 20,
    };
    NIVEAU.store(n, Ordering::Relaxed);
}

pub fn ecrire(niveau: u8, nom: &str, msg: std::fmt::Arguments) {
    if niveau < NIVEAU.load(Ordering::Relaxed) {
        return;
    }
    let date = chrono::Local::now().format("%Y-%m-%d %H:%M:%S,%3f");
    let ligne = format!("{date} - {nom} - {msg}\n");
    if niveau >= 30 {
        let mut e = std::io::stderr().lock();
        let _ = e.write_all(ligne.as_bytes());
        let _ = e.flush();
    } else {
        let mut s = std::io::stdout().lock();
        let _ = s.write_all(ligne.as_bytes());
        let _ = s.flush();
    }
}

#[macro_export]
macro_rules! debug { ($($a:tt)*) => { $crate::journal::ecrire(10, "DEBUG", format_args!($($a)*)) } }
#[macro_export]
macro_rules! info { ($($a:tt)*) => { $crate::journal::ecrire(20, "INFO", format_args!($($a)*)) } }
#[macro_export]
macro_rules! avert { ($($a:tt)*) => { $crate::journal::ecrire(30, "WARNING", format_args!($($a)*)) } }
#[macro_export]
macro_rules! erreur { ($($a:tt)*) => { $crate::journal::ecrire(40, "ERROR", format_args!($($a)*)) } }
