"""Limpieza: panel para ver qué ocupa espacio en la biblioteca (etapa 1: solo lectura)."""
import os, shutil, time, hmac, json, threading
from collections import defaultdict
import requests
from flask import Flask, jsonify, request, Response, send_from_directory

app = Flask(__name__, static_folder="static")
E = os.environ.get
USER, PASS = E("LIMPIEZA_USER", "admin"), E("LIMPIEZA_PASS", "")
RADARR, SONARR = E("RADARR_URL", "http://radarr:7878"), E("SONARR_URL", "http://sonarr:8989")
RADARR_KEY, SONARR_KEY = E("RADARR_API_KEY", ""), E("SONARR_API_KEY", "")
JELLYFIN, JELLYFIN_KEY = E("JELLYFIN_URL", ""), E("JELLYFIN_API_KEY", "")
SEERR, SEERR_KEY = E("SEERR_URL", "http://jellyseerr:5055"), E("SEERR_API_KEY", "")
QB, QB_USER, QB_PASS = E("QB_URL", "http://gluetun:8085"), E("QB_USER", ""), E("QB_PASS", "")
DATA_DIR = E("DATA_DIR", "/data")
TTL = 45
LOG_DIR = E("LOG_DIR", "/log")
LOCK = threading.Lock()
_cache = {"t": 0, "v": None}


@app.before_request
def auth():
    if request.path == "/health":
        return None
    a = request.authorization
    ok = a and PASS and hmac.compare_digest(a.username or "", USER) and hmac.compare_digest(a.password or "", PASS)
    if not ok:
        return Response("Login requerido", 401, {"WWW-Authenticate": 'Basic realm="Limpieza"'})


def get(url, headers=None, params=None, session=None):
    r = (session or requests).get(url, headers=headers, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def arr_history(base, key):
    """Mapa id_de_item -> set(hash de torrents) a partir de los 'grabbed' del historial."""
    out, page = defaultdict(set), 1
    while True:
        d = get(f"{base}/api/v3/history", {"X-Api-Key": key},
                {"page": page, "pageSize": 500, "eventType": 1})
        for r in d.get("records", []):
            iid = r.get("movieId") or r.get("seriesId")
            if iid and r.get("downloadId"):
                out[iid].add(r["downloadId"].lower())
        if page * 500 >= d.get("totalRecords", 0):
            return out
        page += 1


def collect():
    errors, items = [], []
    # --- Seerr: quién pidió qué
    req_movie, req_tv = defaultdict(set), defaultdict(set)
    try:
        skip = 0
        while True:
            d = get(f"{SEERR}/api/v1/request", {"X-Api-Key": SEERR_KEY}, {"take": 100, "skip": skip, "filter": "all"})
            for r in d["results"]:
                m, u = r.get("media", {}), r.get("requestedBy", {})
                who = u.get("jellyfinUsername") or u.get("displayName") or "?"
                if r.get("type") == "movie" or m.get("mediaType") == "movie":
                    req_movie[m.get("tmdbId")].add(who)
                else:
                    req_tv[m.get("tvdbId")].add(who)
            skip += 100
            if skip >= d["pageInfo"]["results"]:
                break
    except Exception as e:
        errors.append(f"Seerr: {e}")
    # --- Jellyfin: quién vio qué
    users, played_movie, played_tv = [], defaultdict(dict), defaultdict(dict)
    jf_series, played_season = {}, defaultdict(dict)  # jf id -> tvdb ; (jf id, n) -> {user: fecha}
    try:
        h = {"Authorization": f'MediaBrowser Token="{JELLYFIN_KEY}"'}
        for u in get(f"{JELLYFIN}/Users", h):
            if u["Policy"].get("IsDisabled"):
                continue
            users.append(u["Name"])
            d = get(f"{JELLYFIN}/Users/{u['Id']}/Items", h,
                    {"Recursive": "true", "IncludeItemTypes": "Movie,Series,Season", "Fields": "ProviderIds",
                     "EnableUserData": "true", "Limit": 5000})
            for it in d["Items"]:
                ud, pid = it.get("UserData", {}), it.get("ProviderIds", {})
                if it["Type"] == "Series" and pid.get("Tvdb"):
                    jf_series[it["Id"]] = int(pid["Tvdb"])
                if not ud.get("Played"):
                    continue
                if it["Type"] == "Season" and it.get("IndexNumber") is not None:
                    played_season[(it.get("SeriesId"), it["IndexNumber"])][u["Name"]] = (ud.get("LastPlayedDate") or "")[:10]
                    continue
                when = (ud.get("LastPlayedDate") or "")[:10]
                if it["Type"] == "Movie" and pid.get("Tmdb"):
                    played_movie[int(pid["Tmdb"])][u["Name"]] = when
                elif it["Type"] == "Series" and pid.get("Tvdb"):
                    played_tv[int(pid["Tvdb"])][u["Name"]] = when
        season_played = {}
        for (sid, n), who in played_season.items():
            if sid in jf_series:
                season_played[(jf_series[sid], n)] = who
    except Exception as e:
        season_played = {}
        errors.append(f"Jellyfin: {e}")
    # --- qBittorrent: torrents
    torrents = {}
    try:
        s = requests.Session()
        s.post(f"{QB}/api/v2/auth/login", data={"username": QB_USER, "password": QB_PASS}, timeout=15)
        for t in get(f"{QB}/api/v2/torrents/info", session=s):
            torrents[t["hash"].lower()] = {"hash": t["hash"], "name": t["name"], "state": t["state"],
                                           "ratio": round(t["ratio"], 2), "size": t["size"],
                                           "seeding": t["state"] in ("uploading", "stalledUP", "forcedUP", "queuedUP")}
    except Exception as e:
        errors.append(f"qBittorrent: {e}")

    def tors(hashes):
        return [torrents[x] for x in hashes if x in torrents]

    # --- Radarr
    try:
        hist = arr_history(RADARR, RADARR_KEY)
        for m in get(f"{RADARR}/api/v3/movie", {"X-Api-Key": RADARR_KEY}):
            if not m.get("hasFile"):
                continue
            q = (m.get("movieFile", {}).get("quality", {}).get("quality", {}) or {}).get("name", "")
            items.append({"id": f"movie-{m['id']}", "kind": "movie", "title": m["title"], "year": m.get("year"),
                          "size": m.get("sizeOnDisk", 0), "added": (m.get("added") or "")[:10], "quality": q,
                          "ext": m.get("tmdbId"), "path": m.get("path"), "requested_by": sorted(req_movie.get(m.get("tmdbId"), [])),
                          "watched_by": played_movie.get(m.get("tmdbId"), {}),
                          "torrents": tors(hist.get(m["id"], []))})
    except Exception as e:
        errors.append(f"Radarr: {e}")
    # --- Sonarr (series y anime)
    try:
        hist = arr_history(SONARR, SONARR_KEY)
        for s_ in get(f"{SONARR}/api/v3/series", {"X-Api-Key": SONARR_KEY}):
            st = s_.get("statistics", {})
            if not st.get("sizeOnDisk"):
                continue
            items.append({"id": f"series-{s_['id']}", "kind": "anime" if s_.get("seriesType") == "anime" else "series",
                          "title": s_["title"], "year": s_.get("year"), "size": st["sizeOnDisk"],
                          "added": (s_.get("added") or "")[:10],
                          "quality": f"{st.get('episodeFileCount', 0)} episodios",
                          "ext": s_.get("tvdbId"), "tmdb": s_.get("tmdbId"),
                          "seasons": [{"id": f"season-{s_['id']}-{x['seasonNumber']}", "n": x["seasonNumber"],
                                       "size": x["statistics"]["sizeOnDisk"],
                                       "episodes": x["statistics"].get("episodeFileCount", 0),
                                       "watched_by": season_played.get((s_.get("tvdbId"), x["seasonNumber"]), {})}
                                      for x in s_.get("seasons", [])
                                      if x.get("statistics", {}).get("sizeOnDisk")], "path": s_.get("path"), "requested_by": sorted(req_tv.get(s_.get("tvdbId"), [])),
                          "watched_by": played_tv.get(s_.get("tvdbId"), {}),
                          "torrents": tors(hist.get(s_["id"], []))})
    except Exception as e:
        errors.append(f"Sonarr: {e}")

    du = shutil.disk_usage(DATA_DIR)
    by_kind = defaultdict(lambda: {"count": 0, "size": 0})
    for i in items:
        by_kind[i["kind"]]["count"] += 1
        by_kind[i["kind"]]["size"] += i["size"]
    orphans = []
    linked = {t["hash"].lower() for i in items for t in i["torrents"]}
    for h, t in torrents.items():
        if h not in linked:
            orphans.append(t)
    prot = load_protected()
    for i in items:
        i["protected"] = i["id"] in prot
    return {"items": items, "users": users, "errors": errors, "orphan_torrents": orphans,
            "summary": {"disk_total": du.total, "disk_free": du.free, "by_kind": by_kind,
                        "torrents_size": sum(t["size"] for t in torrents.values())}}


def load_protected():
    try:
        return set(json.load(open(f"{LOG_DIR}/protected.json")))
    except Exception:
        return set()


def log(entry):
    entry["t"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(f"{LOG_DIR}/limpieza.log", "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


@app.post("/api/protect")
def protect():
    b = request.get_json(force=True)
    p = load_protected()
    (p.add if b.get("on") else p.discard)(b["id"])
    json.dump(sorted(p), open(f"{LOG_DIR}/protected.json", "w"))
    _cache["v"] = None
    return jsonify(ok=True)


def sonarr_dl_seasons(series_id):
    """hash de torrent -> set de temporadas que cubre (según el historial de 'grabbed')."""
    eps = {e["id"]: e["seasonNumber"] for e in get(f"{SONARR}/api/v3/episode", {"X-Api-Key": SONARR_KEY}, {"seriesId": series_id})}
    out, page = defaultdict(set), 1
    while True:
        d = get(f"{SONARR}/api/v3/history", {"X-Api-Key": SONARR_KEY}, {"page": page, "pageSize": 500, "eventType": 1})
        for r in d.get("records", []):
            if r.get("seriesId") == series_id and r.get("downloadId") and r.get("episodeId") in eps:
                out[r["downloadId"].lower()].add(eps[r["episodeId"]])
        if page * 500 >= d.get("totalRecords", 0):
            return out
        page += 1


def plan_for(ids):
    """Qué se borraría, con avisos. ids: movie-N, series-N (serie completa) o season-N-T."""
    fresh = collect()  # el borrado siempre decide con datos frescos
    byid = {i["id"]: i for i in fresh["items"]}
    use = defaultdict(int)
    for i in fresh["items"]:
        for t in i["torrents"]:
            use[t["hash"].lower()] += 1
    # temporadas pedidas por serie (para decidir qué torrents se pueden borrar)
    want = defaultdict(set)
    for iid in ids:
        if iid.startswith("season-"):
            _, sid, n = iid.split("-")
            want[f"series-{sid}"].add(int(n))
    out = []
    for iid in ids:
        kind = iid.split("-")[0]
        sid = f"series-{iid.split('-')[1]}" if kind == "season" else iid
        i = byid.get(sid)
        if not i or kind not in ("movie", "series", "season"):
            out.append({"id": iid, "ok": False, "reason": "no existe (¿ya se borró?)"})
            continue
        season = None
        if kind == "season":
            n = int(iid.split("-")[2])
            season = next((x for x in i["seasons"] if x["n"] == n), None)
            if not season:
                out.append({"id": iid, "ok": False, "reason": "esa temporada no existe o no tiene archivos"})
                continue
        if kind == "series" and any(x.startswith("season-" + iid.split("-")[1] + "-") for x in ids):
            out.append({"id": iid, "ok": False, "reason": "ya elegiste temporadas de esta serie"})
            continue
        title = i["title"] + (f" · Temporada {season['n']}" if season else "")
        size = season["size"] if season else i["size"]
        watched = season["watched_by"] if season else i["watched_by"]
        ok, reason, warns, keep = True, "", [], []
        if i["protected"]:
            ok, reason = False, "está protegido (candado)"
        if not watched:
            warns.append("nadie la vio")
        else:
            missing = [u for u in fresh["users"] if u not in watched]
            if missing:
                warns.append("no la vieron: " + ", ".join(missing))
        others = [u for u in i["requested_by"] if u not in watched]
        if others:
            warns.append("pedida por " + ", ".join(others) + " y aún no la vio")
        if season:
            try:
                cover = sonarr_dl_seasons(int(i["id"].split("-")[1]))
            except Exception as e:
                cover = None
                ok, reason = False, f"no pude leer el historial de Sonarr: {e}"
            if cover is not None:
                present = {x["n"] for x in i["seasons"]}  # solo cuentan las temporadas que aún tienen archivos
                cov = lambda t: cover[t["hash"].lower()] & present
                mine = [t for t in i["torrents"] if cover.get(t["hash"].lower()) and cov(t) <= want[sid]]
                other = [t for t in i["torrents"] if cover.get(t["hash"].lower()) and not cov(t) <= want[sid]]
                keep = [t["hash"].lower() for t in other]
                if other:
                    warns.append("el torrent incluye otras temporadas: se conserva, no libera espacio hasta borrarlo")
                dl = mine
        else:
            dl = i["torrents"]
            shared = [t for t in dl if use[t["hash"].lower()] > 1]
            if shared:
                warns.append("torrent compartido con otro título: no se borra")
                keep = [t["hash"].lower() for t in shared]
        if any(t["seeding"] for t in (dl if ok else [])):
            warns.append("el torrent sigue sembrando")
        out.append({"id": iid, "ok": ok, "reason": reason, "title": title, "size": size, "warnings": warns,
                    "item": i, "season": season["n"] if season else None, "keep_hashes": keep,
                    "torrents": [t for t in (dl if ok else []) if t["hash"].lower() not in keep]})
    return out


@app.post("/api/preview")
def preview():
    ids = request.get_json(force=True)["ids"]
    plan = plan_for(ids)
    for p in plan:
        p.pop("item", None)
        p.pop("torrents", None)
    return jsonify(plan=plan, total=sum(p.get("size", 0) for p in plan if p["ok"]))


def seerr_remove(kind, tmdb, steps):
    try:
        m = requests.get(f"{SEERR}/api/v1/{kind}/{tmdb}", headers={"X-Api-Key": SEERR_KEY}, timeout=30).json()
        mi = (m.get("mediaInfo") or {}).get("id")
        if mi:
            requests.delete(f"{SEERR}/api/v1/media/{mi}", headers={"X-Api-Key": SEERR_KEY}, timeout=30).raise_for_status()
            steps.append("Seerr: medio quitado")
        else:
            steps.append("Seerr: no estaba registrada")
    except Exception as e:
        steps.append(f"Seerr FALLÓ: {e}")


def qb_delete(s, torrents, steps):
    hs = [t["hash"] for t in torrents]
    if not hs:
        steps.append("qBittorrent: sin torrent que borrar")
        return
    try:
        s.post(f"{QB}/api/v2/torrents/delete", data={"hashes": "|".join(hs), "deleteFiles": "true"}, timeout=30).raise_for_status()
        steps.append(f"qBittorrent: {len(hs)} torrent(s) borrado(s) con archivos")
    except Exception as e:
        steps.append(f"qBittorrent FALLÓ: {e}")


@app.post("/api/delete")
def delete():
    b = request.get_json(force=True)
    if b.get("confirm") is not True:
        return jsonify(error="falta confirmación"), 400
    if not LOCK.acquire(blocking=False):
        return jsonify(error="ya hay un borrado en curso"), 409
    try:
        results = []
        s = requests.Session()
        s.post(f"{QB}/api/v2/auth/login", data={"username": QB_USER, "password": QB_PASS}, timeout=15)
        for p in plan_for(b["ids"]):
            r = {"id": p["id"], "title": p.get("title"), "steps": []}
            results.append(r)
            if not p["ok"]:
                r["skipped"] = p["reason"]
                continue
            i = p["item"]
            mid = int(i["id"].split("-")[1])
            excl = "true" if b.get("exclusion") else "false"
            try:
                if i["kind"] == "movie":
                    x = requests.delete(f"{RADARR}/api/v3/movie/{mid}", headers={"X-Api-Key": RADARR_KEY},
                                        params={"deleteFiles": "true", "addImportExclusion": excl}, timeout=60)
                    x.raise_for_status()
                    r["steps"].append("Radarr: borrada con sus archivos")
                elif p["season"] is None:
                    x = requests.delete(f"{SONARR}/api/v3/series/{mid}", headers={"X-Api-Key": SONARR_KEY},
                                        params={"deleteFiles": "true", "addImportListExclusion": excl}, timeout=120)
                    x.raise_for_status()
                    r["steps"].append("Sonarr: serie borrada con todos sus archivos")
                else:
                    H = {"X-Api-Key": SONARR_KEY}
                    files = [f["id"] for f in get(f"{SONARR}/api/v3/episodefile", H, {"seriesId": mid}) if f.get("seasonNumber") == p["season"]]
                    if files:
                        requests.delete(f"{SONARR}/api/v3/episodefile/bulk", headers=H, json={"episodeFileIds": files}, timeout=120).raise_for_status()
                    ser = get(f"{SONARR}/api/v3/series/{mid}", H)
                    for x_ in ser["seasons"]:
                        if x_["seasonNumber"] == p["season"]:
                            x_["monitored"] = False
                    requests.put(f"{SONARR}/api/v3/series/{mid}", headers=H, json=ser, timeout=60).raise_for_status()
                    r["steps"].append(f"Sonarr: {len(files)} archivo(s) borrado(s) y temporada desmonitorizada (no se vuelve a bajar)")
            except Exception as e:
                r["error"] = f"{'Radarr' if i['kind'] == 'movie' else 'Sonarr'} falló, no se tocó nada más: {e}"
                continue
            qb_delete(s, p["torrents"], r["steps"])
            if p["season"] is None:  # solo si se borró la serie/película entera
                if i["kind"] == "movie":
                    seerr_remove("movie", i["ext"], r["steps"])
                else:
                    seerr_remove("tv", i["tmdb"], r["steps"])
            log({"borrado": p["title"], "year": i["year"], "size": p["size"], "steps": r["steps"]})
        try:
            requests.post(f"{JELLYFIN}/Library/Refresh", headers={"Authorization": f'MediaBrowser Token="{JELLYFIN_KEY}"'}, timeout=15)
        except Exception:
            pass
        _cache["v"] = None
        return jsonify(results=results)
    finally:
        LOCK.release()


@app.get("/api/log")
def getlog():
    try:
        return jsonify(lines=open(f"{LOG_DIR}/limpieza.log").read().splitlines()[-100:])
    except Exception:
        return jsonify(lines=[])


@app.get("/api/data")
def data():
    if request.args.get("refresh") or time.time() - _cache["t"] > TTL or _cache["v"] is None:
        _cache.update(t=time.time(), v=collect())
    return jsonify(_cache["v"])


@app.get("/health")
def health():
    return "ok"


@app.get("/")
def index():
    return send_from_directory("static", "index.html")
