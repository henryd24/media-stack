#!/usr/bin/env python3
"""Conecta Prowlarr <-> Sonarr/Radarr <-> qBittorrent por API. Idempotente.
Uso: python3 -I scripts/configure.py   (con el stack ya levantado y ~1 min de arranque)"""
import json, os, re, subprocess, sys, time, urllib.request, urllib.parse, http.cookiejar
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = dict(l.split("=", 1) for l in (ROOT / ".env").read_text().splitlines() if "=" in l and not l.startswith("#"))
CONF = (ROOT / ENV["CONFIG_DIR"]).resolve()
import secrets
QB_USER = os.environ.get("QB_USER", ENV.get("QB_USER", "admin"))
QB_PASS_FILE = CONF / "qbittorrent" / ".qb_pass"

def api_key(app):
    t = (CONF / app / "config.xml").read_text()
    return re.search(r"<ApiKey>(\w+)</ApiKey>", t).group(1)

def call(base, key, method, path, body=None):
    req = urllib.request.Request(base + path, method=method, headers={"X-Api-Key": key, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=30) as r:
        d = r.read(); return json.loads(d) if d else None

def wait(base, key, ver):
    for _ in range(60):
        try: call(base, key, "GET", f"/api/{ver}/system/status"); return
        except Exception: time.sleep(3)
    sys.exit(f"{base} no responde")

def fill(schema, values):
    for f in schema["fields"]:
        if f["name"] in values: f["value"] = values[f["name"]]
    return schema

def schema_for(base, key, ver, path, impl):
    return next(s for s in call(base, key, "GET", f"/api/{ver}/{path}/schema") if s["implementation"] == impl)

# ---- qBittorrent: credenciales + rutas
def setup_qbit():
    if QB_PASS_FILE.exists(): pw = QB_PASS_FILE.read_text().strip()
    else: pw = secrets.token_urlsafe(14)
    base = "http://127.0.0.1:8085"
    cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    def login(u, p):
        try:
            r = op.open(base + "/api/v2/auth/login", urllib.parse.urlencode({"username": u, "password": p}).encode()).read()
        except urllib.error.HTTPError:
            return False
        return r.strip() != b"Fails."
    for _ in range(40):
        try: urllib.request.urlopen(base, timeout=3); break
        except Exception: time.sleep(3)
    if not login(QB_USER, pw):
        logs = subprocess.run(["docker", "logs", "qbittorrent"], capture_output=True, text=True).stdout + ""
        m = re.findall(r"temporary password[^:]*: (\S+)", logs)
        if not m or not login("admin", m[-1]): sys.exit("qBittorrent: no pude entrar (¿ya configurado con otra clave? borra config/qbittorrent/.qb_pass y usa tu clave)")
    prefs = {"web_ui_username": QB_USER, "web_ui_password": pw, "save_path": "/data/torrents",
             "auto_tmm_enabled": True, "torrent_changed_tmm_enabled": True, "save_path_changed_tmm_enabled": True,
             "web_ui_host_header_validation_enabled": False, "web_ui_csrf_protection_enabled": False}
    op.open(base + "/api/v2/app/setPreferences", urllib.parse.urlencode({"json": json.dumps(prefs)}).encode())
    QB_PASS_FILE.write_text(pw); QB_PASS_FILE.chmod(0o600)
    print(f"qBittorrent OK  usuario={QB_USER}  clave en {QB_PASS_FILE}")
    return pw

def setup_arr(name, port, cat, root, catfield, qpw):
    base, key = f"http://127.0.0.1:{port}", api_key(name)
    wait(base, key, "v3")
    if not any(r["path"] == root for r in call(base, key, "GET", "/api/v3/rootfolder")):
        call(base, key, "POST", "/api/v3/rootfolder", {"path": root})
    if not any(c["name"] == "qBittorrent" for c in call(base, key, "GET", "/api/v3/downloadclient")):
        s = fill(schema_for(base, key, "v3", "downloadclient", "QBittorrent"),
                 {"host": "gluetun", "port": 8085, "username": QB_USER, "password": qpw, catfield: cat})
        s.update(name="qBittorrent", enable=True); call(base, key, "POST", "/api/v3/downloadclient", s)
    # hardlinks en vez de copiar
    mm = call(base, key, "GET", "/api/v3/config/mediamanagement"); mm["copyUsingHardlinks"] = True
    call(base, key, "PUT", f"/api/v3/config/mediamanagement/{mm['id']}", mm)
    print(f"{name} OK  root={root}  cliente=qBittorrent")
    return key

def setup_prowlarr(apps):
    base, key = "http://127.0.0.1:9696", api_key("prowlarr")
    wait(base, key, "v1")
    have = {a["name"] for a in call(base, key, "GET", "/api/v1/applications")}
    for name, port, k in apps:
        if name in have: continue
        s = fill(schema_for(base, key, "v1", "applications", name),
                 {"prowlarrUrl": "http://prowlarr:9696", "baseUrl": f"http://{name.lower()}:{port}", "apiKey": k, "syncLevel": "fullSync"})
        s.update(name=name, syncLevel="fullSync"); call(base, key, "POST", "/api/v1/applications", s)
    print("Prowlarr OK  apps=Sonarr,Radarr (los indexers los agregas tú en la UI; se sincronizan solos)")

# ---- Idioma: preferir releases con audio latino + original; descartar los "solo latino".
# Edita estas dos listas si quieres otro idioma (p. ej. "castellano").
LANG_TERM = r"\b(latino|latam|es[-. ]?419|spa[-. ]?lat)\b"
DUAL_TERM = r"\b(dual|multi|eng(lish)?|ingl[eé]s)\b"
LANG_CFS = {   # nombre: (puntaje, especificaciones)
    "Latino + Original (Dual/Multi)": (1000, [("ReleaseTitleSpecification", False, {"value": LANG_TERM}),
                                              ("ReleaseTitleSpecification", False, {"value": DUAL_TERM})]),
    "Solo Latino (sin idioma original)": (-10000, [("ReleaseTitleSpecification", False, {"value": LANG_TERM}),
                                                   ("LanguageSpecification", True, {"value": -2, "exceptLanguage": False})]),
}
LANG_PROFILES = {"sonarr": ["WEB-1080p", "WEB-2160p"], "radarr": ["HD Bluray + WEB", "UHD Bluray + WEB"]}

def setup_idioma(name, port, key):
    base = f"http://127.0.0.1:{port}"
    have = {c["name"]: c for c in call(base, key, "GET", "/api/v3/customformat")}
    ids = {}
    for cf, (score, specs) in LANG_CFS.items():
        body = {"name": cf, "includeCustomFormatWhenRenaming": False, "specifications": [
            {"name": f"{i}-{impl}", "implementation": impl, "negate": neg, "required": True,
             "fields": [{"name": k, "value": v} for k, v in f.items()]} for i, (impl, neg, f) in enumerate(specs)]}
        if cf in have:
            body["id"] = have[cf]["id"]; r = call(base, key, "PUT", f"/api/v3/customformat/{body['id']}", body)
        else: r = call(base, key, "POST", "/api/v3/customformat", body)
        ids[cf] = (r["id"], score)
    done = []
    for p in call(base, key, "GET", "/api/v3/qualityprofile"):
        if p["name"] not in LANG_PROFILES[name]: continue
        for cf, (i, score) in ids.items():
            e = next((x for x in p["formatItems"] if x["format"] == i), None)
            if e: e["score"] = score
            else: p["formatItems"].append({"format": i, "name": cf, "score": score})
        call(base, key, "PUT", f"/api/v3/qualityprofile/{p['id']}", p); done.append(p["name"])
    print(f"{name} idioma OK  perfiles={done or 'ninguno aún (Recyclarr los crea; vuelve a ejecutar)'}")

def setup_recyclarr(sk, rk):
    """Escribe recyclarr.env con las API keys si falta y lanza una sincronización (crea los perfiles TRaSH)."""
    envf = ROOT / "recyclarr.env"
    if not envf.exists():
        envf.write_text(f"RADARR_API_KEY={rk}\nSONARR_API_KEY={sk}\n"); envf.chmod(0o600)
        subprocess.run(["docker", "compose", "up", "-d", "--force-recreate", "recyclarr"], cwd=ROOT, capture_output=True)
    r = subprocess.run(["docker", "exec", "recyclarr", "recyclarr", "sync"], capture_output=True, text=True)
    print("Recyclarr", "OK (perfiles TRaSH sincronizados)" if r.returncode == 0 else "sync falló (revisa `docker logs recyclarr`)")

# ---- Bazarr: sincronizar subtítulos con el audio (ffsubsync, incluido en Bazarr) y puntaje mínimo más flexible
def setup_bazarr():
    cfg = (CONF / "bazarr" / "config" / "config.yaml")
    for _ in range(40):
        if cfg.exists(): break
        time.sleep(3)
    m = re.search(r"^\s+apikey: (\S+)", cfg.read_text(), re.M) if cfg.exists() else None
    if not m: print("Bazarr: sin config.yaml aún; vuelve a ejecutar"); return
    data = urllib.parse.urlencode({"settings-subsync-use_subsync": "true", "settings-subsync-use_subsync_threshold": "false",
                                   "settings-general-minimum_score": "80",
                                   # sin búsqueda de framerate: llegó a estirar subtítulos y desfasarlos de forma creciente
                                   "settings-subsync-gss": "false", "settings-subsync-no_fix_framerate": "true"}).encode()
    req = urllib.request.Request("http://127.0.0.1:6767/api/system/settings", data=data, headers={"X-API-KEY": m.group(1)})
    try: urllib.request.urlopen(req, timeout=30); print("Bazarr OK  subsync activado, puntaje mínimo series=80")
    except Exception as e: print(f"Bazarr: no pude aplicar ajustes ({e})")

if __name__ == "__main__":
    pw = setup_qbit()
    sk = setup_arr("sonarr", 8989, "tv", "/data/media/tv", "tvCategory", pw)
    rk = setup_arr("radarr", 7878, "movies", "/data/media/movies", "movieCategory", pw)
    setup_prowlarr([("Sonarr", 8989, sk), ("Radarr", 7878, rk)])
    setup_recyclarr(sk, rk)
    setup_idioma("radarr", 7878, rk); setup_idioma("sonarr", 8989, sk)
    setup_bazarr()
    print("\nFalta (UI): indexers en Prowlarr, Bazarr (proveedores+Sonarr/Radarr), Jellyseerr (login Jellyfin) y libraries en Jellyfin.")
