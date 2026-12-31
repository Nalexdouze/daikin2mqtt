#!/usr/bin/env python3
"""Essais de daikin2mqtt (Rust) sans climatiseur ni broker.

Faux adaptateurs Daikin (un serveur HTTP local par unité) et faux broker MQTT. Les deux versions Python
(python/daikin2mqtt_status.py et python/daikin2mqtt_cmd.py) et la version Rust passent les mêmes scénarios :
1. cycle d'état : mêmes messages (sujets, ordre des champs, retenue), mêmes annonces HA, SSID manquant
   lu dans basic_info et enregistré dans config.json, réponse illisible et erreur HTTP ignorées ;
2. commandes : mêmes requêtes set_control_info (ordre et valeurs) et même état republié, pour les commandes
   du sujet `command`, de l'entité climate de HA (`mode/set`, `temperature/set`, `fan_mode/set`),
   la consigne de repli (stemp « -- » → dt<mode>) et les erreurs (mode inconnu, unité inconnue).

Usage : python3 essais/essai.py <exécutable daikin2mqtt à tester>
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ICI = os.path.dirname(os.path.abspath(__file__))
MODULE = os.path.dirname(ICI)
EXE = sys.argv[1]
ECHECS = []


def verifier(cond, msg):
    print(("  ok   " if cond else "  ÉCHEC ") + msg)
    if not cond:
        ECHECS.append(msg)


# --- Faux broker MQTT 3.1.1 (publications, abonnements, envoi de commandes) --------------------------

class FauxBroker:
    def __init__(self):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.messages = []  # (sujet, charge, retenu)
        self.abonnements = []
        self.volonte = None
        self.c = None
        threading.Thread(target=self._servir, daemon=True).start()

    def _lire(self, n):
        b = b""
        while len(b) < n:
            p = self.c.recv(n - len(b))
            if not p:
                raise EOFError
            b += p
        return b

    @staticmethod
    def _chaine(b, i):
        n = int.from_bytes(b[i:i + 2], "big")
        return b[i + 2:i + 2 + n], i + 2 + n

    def _servir(self):
        self.c, _ = self.srv.accept()
        try:
            while True:
                entete = self._lire(1)[0]
                taille, mult = 0, 1
                while True:
                    o = self._lire(1)[0]
                    taille += (o & 0x7F) * mult
                    mult *= 128
                    if not o & 0x80:
                        break
                corps = self._lire(taille)
                genre = entete >> 4
                if genre == 1:  # CONNECT : nom de protocole, niveau, drapeaux, keepalive, client id, volonté
                    _, i = self._chaine(corps, 0)
                    drapeaux = corps[i + 1]
                    _, i = self._chaine(corps, i + 4)
                    if drapeaux & 0x04:
                        s, i = self._chaine(corps, i)
                        m, i = self._chaine(corps, i)
                        self.volonte = (s.decode(), m.decode())
                    self.c.sendall(b"\x20\x02\x00\x00")
                elif genre == 3:  # PUBLISH
                    qos = (entete >> 1) & 3
                    s, i = self._chaine(corps, 0)
                    if qos:
                        self.c.sendall(b"\x40\x02" + corps[i:i + 2])
                        i += 2
                    self.messages.append((s.decode(), corps[i:].decode(), bool(entete & 1)))
                elif genre == 8:  # SUBSCRIBE
                    pid, i = corps[:2], 2
                    codes = b""
                    while i < len(corps):
                        s, i = self._chaine(corps, i)
                        i += 1
                        self.abonnements.append(s.decode())
                        codes += b"\x00"
                    self.c.sendall(bytes([0x90, 2 + len(codes)]) + pid + codes)
                elif genre == 12:
                    self.c.sendall(b"\xd0\x00")
                elif genre == 14:
                    return
        except (EOFError, OSError):
            pass

    def envoyer(self, sujet, charge):
        s, p = sujet.encode(), charge.encode()
        corps = len(s).to_bytes(2, "big") + s + p
        self.c.sendall(bytes([0x30, len(corps)]) + corps)  # < 128 octets

    def sur(self, sujet):
        return [json.loads(c) for s, c, _ in self.messages if s == sujet]


# --- Faux adaptateur Daikin ---------------------------------------------------------------------------

CONTROLE = ("ret=OK,pow=1,mode=4,adv=,stemp=21.0,shum=0,dt1=25.0,dt2=M,dt3=25.0,dt4=21.0,dt5=21.0,dt7=25.0,"
            "dh1=AUTO,dh2=50,dh3=0,dh4=0,dh5=0,dh7=AUTO,dhh=50,b_mode=4,b_stemp=21.0,b_shum=0,alert=255,"
            "f_rate=A,f_dir=0,b_f_rate=A,b_f_dir=0,dfr1=5,dfr2=5,dfr3=5,dfr4=A,dfr5=A,dfr6=5,dfr7=5,dfrh=5")


class FauxDaikin:
    def __init__(self, ssid, sensor_casse=False, week_500=False, controle_ventilation=False):
        self.ssid = ssid
        self.sensor_casse = sensor_casse
        self.week_500 = week_500
        self.controle = dict(x.split("=") for x in CONTROLE.split(","))
        if controle_ventilation:  # le BRP met stemp et shum à « -- » en ventilation
            self.controle.update(mode="6", stemp="--", shum="--", dt4="20.5")
        self.requetes = []
        moi = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                chemin, _, requete = self.path.partition("?")
                code, corps = 200, None
                if chemin == "/common/basic_info":
                    corps = (f"ret=OK,type=aircon,reg=eu,dst=1,ver=1_14_88,rev=C3FF8A6,pow={moi.controle['pow']},err=0,"
                             f"location=0,name=%62%75%72%65%61%75,icon=0,method=home only,port=30050,id=,pw=,"
                             f"lpw_flag=0,adp_kind=3,pv=3.40,cpv=3,cpv_minor=40,led=1,en_setzone=1,mac=A408EA123456,"
                             f"ssid={moi.ssid},adp_mode=run,en_hol=0,ssid1=Maison,radio1=-56,grp_name=,en_grp=0")
                elif chemin == "/aircon/get_sensor_info":
                    corps = "ret=OK,bad" if moi.sensor_casse else "ret=OK,htemp=21.5,hhum=-,otemp=7.0,err=0,cmpfreq=24,mompow=3"
                elif chemin == "/aircon/get_control_info":
                    corps = ",".join(f"{k}={v}" for k, v in moi.controle.items())
                elif chemin == "/aircon/get_week_power":
                    code, corps = (500, "") if moi.week_500 else (200, "ret=OK,today_runtime=601,datas=0/0/0/0/0/0/1000")
                elif chemin == "/aircon/set_control_info":
                    moi.requetes.append(requete)
                    for k, v in urllib.parse.parse_qsl(requete, keep_blank_values=True):
                        moi.controle[k] = v
                    corps = "ret=OK"
                else:
                    code, corps = 404, "ret=PARAM NG"
                b = corps.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.ip = f"127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def unites():
    return [FauxDaikin("DaikinAP00001"),
            FauxDaikin("DaikinAP00002", sensor_casse=True, week_500=True, controle_ventilation=True),
            FauxDaikin("DaikinAP00003")]


def config(u, broker_port):
    return {"log_level": "INFO",
            "mqtt": {"prefix_topic": "daikin", "broker": "127.0.0.1", "port": broker_port, "username": "", "password": ""},
            "daikin": {"status_period": 3600, "basic_info_period": 3600},
            "inverters": [{"ip_addr": u[0].ip, "friendly_name": "bureau", "ssid": "DaikinAP00001"},
                          {"ip_addr": u[1].ip, "friendly_name": "chambre", "ssid": "DaikinAP00002"},
                          {"ip_addr": u[2].ip, "friendly_name": "salon"}]}  # SSID à découvrir


# Commandes (sujet relatif à daikin/<ssid>/, charge)
COMMANDES = [
    ("DaikinAP00001", "command", '{"pow": "1", "mode": "4", "stemp": "21.5", "f_rate": "A"}'),
    ("DaikinAP00001", "command", '{"pow": "0"}'),
    ("DaikinAP00001", "mode/set", "cool"),
    ("DaikinAP00001", "temperature/set", "23"),
    ("DaikinAP00001", "fan_mode/set", "silent"),
    ("DaikinAP00001", "command", '{"stemp": 22.5, "f_dir": 3}'),
    ("DaikinAP00002", "mode/set", "heat"),       # stemp « -- » → repli sur dt4
    ("DaikinAP00002", "mode/set", "off"),
    ("DaikinAP00001", "mode/set", "turbo"),      # inconnu : rien d'envoyé
    ("DaikinAP00001", "fan_mode/set", "9"),      # inconnu
    ("DaikinAP09999", "command", '{"pow": "1"}'),  # unité inconnue
]


# --- Versions Python de référence -------------------------------------------------------------------

def bouchons():
    """paho et requests (inutiles ici) remplacés par des bouchons ; requests via urllib, mêmes paramètres."""
    paho, pmqtt, client = (types.ModuleType(n) for n in ("paho", "paho.mqtt", "paho.mqtt.client"))
    client.Client = object
    client.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
    req = types.ModuleType("requests")
    req.RequestException = type("RequestException", (Exception,), {})

    def get(url, params=None, timeout=None):
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return types.SimpleNamespace(status_code=r.status, text=r.read().decode("iso-8859-1"))
        except urllib.error.HTTPError as e:
            return types.SimpleNamespace(status_code=e.code, text="")
        except OSError as e:
            raise req.RequestException(str(e))

    req.get = get
    sys.modules.update({"paho": paho, "paho.mqtt": pmqtt, "paho.mqtt.client": client, "requests": req})


def charger(fichier, dossier):
    source = open(os.path.join(MODULE, "python", fichier), encoding="utf-8").read()
    cwd = os.getcwd()
    os.chdir(dossier)
    try:
        mod = types.ModuleType(fichier)
        exec(compile(source, fichier, "exec"), mod.__dict__)
    finally:
        os.chdir(cwd)
    mod.logging.disable(mod.logging.CRITICAL)
    mod.time = types.SimpleNamespace(time=time.time, sleep=lambda s: None)
    return mod


class FinCycle(Exception):
    pass


class FauxClient:
    def __init__(self):
        self.messages = []

    def publish(self, sujet, charge, retain=False):
        self.messages.append((sujet, charge, retain))


def python_etat(d):
    bouchons()
    u = unites()
    json.dump(config(u, 1), open(os.path.join(d, "config.json"), "w"))
    mod = charger("daikin2mqtt_status.py", d)
    c = FauxClient()
    mod.init_mqtt = lambda: c
    mod.publish = lambda cl, s, p, retain=False: c.messages.append((s, json.dumps(p), retain))

    def fin(_):
        raise FinCycle

    mod.time = types.SimpleNamespace(time=time.time, sleep=fin)
    cwd = os.getcwd()
    os.chdir(d)  # save_config() écrit ./config.json
    try:
        mod.main()
    except FinCycle:
        pass
    finally:
        os.chdir(cwd)
    ssid3 = json.load(open(os.path.join(d, "config.json")))["inverters"][2].get("ssid")
    return c.messages, ssid3


def python_commandes(d):
    u = unites()
    cfg = config(u, 1)
    cfg["inverters"][2]["ssid"] = "DaikinAP00003"
    json.dump(cfg, open(os.path.join(d, "config.json"), "w"))
    mod = charger("daikin2mqtt_cmd.py", d)
    c = FauxClient()
    for ssid, suffixe, charge in COMMANDES:
        msg = types.SimpleNamespace(topic=f"daikin/{ssid}/{suffixe}", payload=charge.encode())
        mod.on_message(c, None, msg)
    return [x.requetes for x in u], c.messages


# --- Déroulé ---------------------------------------------------------------------------------------------

def cle_ordre(charge):
    return json.dumps(json.loads(charge), ensure_ascii=False)


def main():
    with tempfile.TemporaryDirectory() as d_py, tempfile.TemporaryDirectory() as d_rs:
        py_etat, py_ssid3 = python_etat(d_py)
        py_req, py_cmd = python_commandes(d_py)

        u = unites()
        broker = FauxBroker()
        chemin = os.path.join(d_rs, "config.json")
        json.dump(config(u, broker.port), open(chemin, "w"))
        journal = open(os.path.join(d_rs, "journal.txt"), "w+")
        daemon = subprocess.Popen([EXE, chemin], stdout=journal, stderr=subprocess.STDOUT)
        try:
            time.sleep(2)
            print("1. Cycle d'état")
            rs = [(s, c, r) for s, c, r in broker.messages]
            py_ann = {s: json.loads(c) for s, c, r in py_etat if s.startswith("homeassistant/")}
            rs_ann = {s: json.loads(c) for s, c, r in rs if s.startswith("homeassistant/") and r}
            verifier(py_ann == rs_ann, f"annonces HA identiques à Python ({len(rs_ann)} / {len(py_ann)})")
            py_msgs = [(s, cle_ordre(c), r) for s, c, r in py_etat if s.startswith("daikin/")]
            rs_msgs = [(s, cle_ordre(c), r) for s, c, r in rs if s.startswith("daikin/")]
            verifier(py_msgs == rs_msgs, f"messages d'état identiques, ordre et retenue compris ({len(rs_msgs)} / {len(py_msgs)})")
            if py_msgs != rs_msgs:
                for a, b in zip(py_msgs, rs_msgs):
                    if a != b:
                        print("     Python :", a)
                        print("     Rust   :", b)
                        break
            sujets = [s for s, _, _ in rs_msgs]
            verifier("daikin/DaikinAP00002/sensor" not in sujets and "daikin/DaikinAP00002/week_power" not in sujets,
                     "réponse illisible et HTTP 500 : rien de publié")
            ssid3 = json.load(open(chemin))["inverters"][2].get("ssid")
            verifier(ssid3 == "DaikinAP00003" == py_ssid3, f"SSID manquant lu et enregistré ({ssid3})")
            verifier(sorted(broker.abonnements) == sorted(f"daikin/+/{s}" for s in
                     ("command", "mode/set", "temperature/set", "fan_mode/set")), "abonnements aux 4 sujets de commande")

            print("2. Commandes")
            debut = len(broker.messages)
            for ssid, suffixe, charge in COMMANDES:
                broker.envoyer(f"daikin/{ssid}/{suffixe}", charge)
            time.sleep(len(COMMANDES) + 1.5)
            rs_req = [x.requetes for x in u]
            verifier(rs_req == py_req, "requêtes set_control_info identiques à Python (ordre et valeurs)")
            if rs_req != py_req:
                print("     Python :", py_req)
                print("     Rust   :", rs_req)
            rs_cmd = [(s, cle_ordre(c), r) for s, c, r in broker.messages[debut:] if s.startswith("daikin/")]
            py_cmd2 = [(s, cle_ordre(c), r) for s, c, r in py_cmd]
            verifier(rs_cmd == py_cmd2, f"états republiés identiques ({len(rs_cmd)} / {len(py_cmd2)})")
            verifier(rs_req[1][0].startswith("pow=1&mode=4&stemp=20.5&shum=0"), "stemp « -- » remplacé par dt4, shum par 0")
            verifier(len(rs_req[0]) == 6, f"commandes inconnues ignorées (6 envoyées à l'unité 1 : {len(rs_req[0])})")
        finally:
            daemon.terminate()
            code = daemon.wait(5)
        verifier(code == 0, f"arrêt propre sur SIGTERM (code {code})")
        journal.seek(0)
        texte = journal.read()
        verifier("Mode Home Assistant inconnu pour DaikinAP00001: turbo" in texte
                 and "L'unité avec SSID 'DaikinAP09999' non trouvée" in texte, "erreurs de commande journalisées")
        if ECHECS:
            print(texte[-3000:])

    print("Résultat :", "OK" if not ECHECS else f"{len(ECHECS)} échec(s)")
    sys.exit(1 if ECHECS else 0)


if __name__ == "__main__":
    main()
