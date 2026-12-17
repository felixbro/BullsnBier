"""Abgleich Darts-Rechner ↔ Trainings-Rechner.

Standard (lokal, ohne Cloud):
  Darts-Rechner → Kameras › Trainingsdaten › „Auf USB-Stick“ oder „Als ZIP herunterladen“
                  → BnB-Training_<Board>_<zeit>.zip  (Ordner <Board>/<sid>/cam*.jpg + meta.json)
  Trainer       → „1 · Importieren“ (ZIP wählen) … „3 · Modell exportieren“ → BnB-Modell_<zeit>.zip
  Darts-Rechner → „Modell vom Stick“ oder „Modell-Datei wählen …“ (ZIP aus dem Trainer oder tips.onnx)
  EXPORT_DIR=/pfad          fester Zielordner statt USB-Stick (optional)

Optional über Nextcloud (WebDAV) oder einen geteilten Ordner – config.env:
  SYNC_URL=https://cloud.example.de/remote.php/dav/files/<user>/BullsnBier-Sync   (oder Ordnerpfad)
  SYNC_USER=<user>          SYNC_PASS=<Nextcloud-App-Passwort>
  SETUP_NAME=Buschi         (Name dieses Boards, Unterordner für die Trainingsdaten)
  SYNC_AUTO_MODEL=0         (1 = beim Start nach neuem Modell schauen und installieren)

Ohne Konto-Zugang (empfohlen am Board) – zwei Nextcloud-Freigabelinks:
  SYNC_UPLOAD_LINK=https://cloud.example.de/s/AbCd…   „Dateiablage“ (nur hochladen, nichts sehen)
  SYNC_UPLOAD_PASS=…                                   Passwort der Freigabe (optional)
  SYNC_MODEL_LINK=https://cloud.example.de/s/XyZ…     Ordner „models“, nur lesen
  SYNC_MODEL_PASS=…
  SYNC_AUTO_UPLOAD=1        markierte Würfe automatisch hochladen (wenn kein Spiel läuft)

Ablage:
  train/<SETUP_NAME>/batch_<zeit>.zip   ← Darts-Rechner lädt hoch
  models/tips.onnx + models/latest.json ← Trainings-Rechner veröffentlicht
"""
import base64, getpass, io, json, os, re, shutil, socket, sys, tempfile, threading, time, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET

from .config import DATA

URL = os.environ.get("SYNC_URL", "").strip().rstrip("/")
USER = os.environ.get("SYNC_USER", "").strip()
PASS = os.environ.get("SYNC_PASS", "").strip()
SETUP = os.environ.get("SETUP_NAME", "").strip() or socket.gethostname()
AUTO_MODEL = os.environ.get("SYNC_AUTO_MODEL", "0").strip() == "1"
UP_LINK, UP_PASS = os.environ.get("SYNC_UPLOAD_LINK", "").strip(), os.environ.get("SYNC_UPLOAD_PASS", "").strip()
MODEL_LINK, MODEL_PASS = os.environ.get("SYNC_MODEL_LINK", "").strip(), os.environ.get("SYNC_MODEL_PASS", "").strip()
AUTO_UPLOAD = os.environ.get("SYNC_AUTO_UPLOAD", "0").strip() == "1"
AUTO_MIN = int(os.environ.get("SYNC_AUTO_MIN", 10))   # ab so vielen fertigen Würfen hochladen (spätestens nach 12 h)
TRAIN_DIR = os.path.join(DATA, "train")
MODEL_DIR = os.path.join(DATA, "models")
UPLOADED = os.path.join(TRAIN_DIR, "_uploaded.json")
_lock = threading.Lock()


class Remote:
    """Minimaler WebDAV-Client (nur Standardbibliothek) – oder lokaler Ordner, wenn url kein http ist."""

    def __init__(self, url=URL, user=USER, pw=PASS):
        self.url, self.local = url.rstrip("/"), not url.lower().startswith("http")
        self.auth = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode() if user else None

    def _req(self, method, path, data=None, headers=None, timeout=60):
        """Mit Wiederholung bei abgebrochener Verbindung (Proxy/TLS: „EOF occurred in violation of protocol“)."""
        for attempt in range(3):
            if hasattr(data, "seek"):
                data.seek(0)
            r = urllib.request.Request(self.full(path), data=data, method=method,
                                       headers={**({"Authorization": self.auth} if self.auth else {}), **(headers or {})})
            try:
                return urllib.request.urlopen(r, timeout=timeout)
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, ConnectionError, OSError) as e:
                if attempt == 2:
                    raise RuntimeError(f"{method} {path}: Verbindung abgebrochen ({getattr(e, 'reason', e)})") from e
                time.sleep(2 * (attempt + 1))

    def full(self, path):
        return self.url + "/" + urllib.parse.quote(path.strip("/"))

    def copy(self, src, dst):
        """Serverseitig kopieren (WebDAV COPY) – nichts wird herunter- oder hochgeladen."""
        if self.local:
            os.makedirs(os.path.dirname(self._p(dst)), exist_ok=True)
            return shutil.copyfile(self._p(src), self._p(dst))
        self._req("COPY", src, headers={"Destination": self.full(dst), "Overwrite": "T"}).read()

    @classmethod
    def share(cls, link, pw=""):
        """Nextcloud-Freigabelink https://host/s/TOKEN → öffentliches WebDAV (Token als Benutzer)."""
        u = urllib.parse.urlparse(link)
        parts = u.path.rstrip("/").split("/")
        if "s" not in parts:
            raise ValueError("Freigabelink erwartet: https://…/s/TOKEN")
        i = parts.index("s")
        base = f"{u.scheme}://{u.netloc}{'/'.join(parts[:i])}/public.php/webdav"
        r = cls(base, parts[i + 1], pw)
        r.is_share = True
        return r

    is_share = False

    def _p(self, path):
        return os.path.join(self.url, *path.strip("/").split("/"))

    def mkdirs(self, path):
        if self.local:
            return os.makedirs(self._p(path), exist_ok=True)
        cur = ""
        for part in [""] + path.strip("/").split("/"):   # erst den Basisordner selbst
            cur = (cur + "/" + part) if part else ""
            try:
                self._req("MKCOL", cur)
            except urllib.error.HTTPError as e:
                if e.code not in (405, 409, 301):   # 405 = existiert schon
                    raise

    def put_file(self, path, src):
        if self.local:
            os.makedirs(os.path.dirname(self._p(path)), exist_ok=True)
            return shutil.copyfile(src, self._p(path))
        with open(src, "rb") as f:
            self._req("PUT", path, data=f, headers={"Content-Length": str(os.path.getsize(src))}, timeout=600).read()

    def put_bytes(self, path, b):
        if self.local:
            os.makedirs(os.path.dirname(self._p(path)), exist_ok=True)
            return open(self._p(path), "wb").write(b)
        self._req("PUT", path, data=b, headers={"Content-Length": str(len(b))}).read()

    def get(self, path, dst=None):
        """Datei holen → bytes, oder nach dst schreiben. None, wenn es sie nicht gibt."""
        try:
            if self.local:
                if not os.path.exists(self._p(path)):
                    return None
                if dst:
                    return shutil.copyfile(self._p(path), dst)
                return open(self._p(path), "rb").read()
            with self._req("GET", path, timeout=600) as r:
                if dst:
                    with open(dst, "wb") as f:
                        shutil.copyfileobj(r, f)
                    return dst
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def ls(self, path):
        """Dateinamen in einem Ordner (leer, wenn es ihn nicht gibt)."""
        if self.local:
            p = self._p(path)
            return sorted(os.listdir(p)) if os.path.isdir(p) else []
        try:
            with self._req("PROPFIND", path, data=b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>',
                           headers={"Depth": "1", "Content-Type": "application/xml"}) as r:
                root = ET.fromstring(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            raise
        names = []
        for resp in root.findall("{DAV:}response"):
            href = urllib.parse.unquote(resp.findtext("{DAV:}href", "")).rstrip("/")
            names.append(href.rsplit("/", 1)[-1])
        own = urllib.parse.unquote(self.url + "/" + path.strip("/")).rstrip("/").rsplit("/", 1)[-1]
        return sorted(n for n in names[1:] if n and n != own) if names else []


def configured():
    return bool(URL or UP_LINK or MODEL_LINK)


def up_remote():
    """Ziel fürs Hochladen: Ablage-Link (flach, nur schreiben) oder Konto-Ordner train/<Board>/."""
    if UP_LINK:
        return Remote.share(UP_LINK, UP_PASS), ""
    if URL:
        return Remote(), f"train/{SETUP}/"
    raise RuntimeError("Kein Upload-Ziel: SYNC_UPLOAD_LINK oder SYNC_URL fehlt")


def model_remote():
    if MODEL_LINK:
        return Remote.share(MODEL_LINK, MODEL_PASS), ""
    if URL:
        return Remote(), "models/"
    raise RuntimeError("Keine Modell-Quelle: SYNC_MODEL_LINK oder SYNC_URL fehlt")


# ───────────── Darts-Rechner: Trainingsdaten hochladen ─────────────

def _meta(sid):
    try:
        with open(os.path.join(TRAIN_DIR, sid, "meta.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _uploaded():
    try:
        return set(json.load(open(UPLOADED)))
    except Exception:
        return set()


def pending():
    """Fertig markierte Würfe, die noch nicht hochgeladen sind (+ ältere Pfeile im selben Bild)."""
    if not os.path.isdir(TRAIN_DIR):
        return [], 0
    done, todo = _uploaded(), 0
    ready = []
    for sid in sorted(d for d in os.listdir(TRAIN_DIR) if not d.startswith("_")):
        m = _meta(sid)
        if not m:
            continue
        if m.get("status") == "ok" and sid not in done:
            ready.append(sid)
        elif m.get("status") in ("corrected", "unknown"):
            todo += 1
    return ready, todo


def _mark_sent(sids):
    os.makedirs(TRAIN_DIR, exist_ok=True)
    json.dump(sorted(_uploaded() | set(sids)), open(UPLOADED, "w"))


# ───────────── Lokal: USB-Stick / Download / Modell aus Datei ─────────────

EXPORT_DIR = os.environ.get("EXPORT_DIR", "").strip()
SAFE_SETUP = re.sub(r"[^A-Za-z0-9_-]+", "_", SETUP).strip("_") or "Board"


def drives():
    """Beschreibbare Ziele: EXPORT_DIR (falls gesetzt) + eingesteckte USB-Sticks."""
    out = []
    if EXPORT_DIR:
        try:
            os.makedirs(EXPORT_DIR, exist_ok=True)
            out.append({"path": EXPORT_DIR, "name": os.path.basename(EXPORT_DIR.rstrip("/\\")) or EXPORT_DIR})
        except OSError:
            pass
    if sys.platform.startswith("win"):
        try:
            import ctypes, string
            k32 = ctypes.windll.kernel32
            mask = k32.GetLogicalDrives()
            for i, letter in enumerate(string.ascii_uppercase):
                root = f"{letter}:\\"
                if mask >> i & 1 and k32.GetDriveTypeW(root) == 2 and os.path.isdir(root):   # 2 = Wechseldatenträger
                    lbl = ctypes.create_unicode_buffer(64)
                    k32.GetVolumeInformationW(root, lbl, 64, None, None, None, None, 0)
                    out.append({"path": root, "name": f"{lbl.value or 'USB'} ({letter}:)"})
        except Exception:
            pass
    else:
        try:
            user = getpass.getuser()
        except Exception:
            user = ""
        for base in (f"/media/{user}", f"/run/media/{user}", "/media"):
            if not os.path.isdir(base):
                continue
            for n in sorted(os.listdir(base)):
                p = os.path.join(base, n)
                if os.path.ismount(p) and os.access(p, os.W_OK) and all(d["path"] != p for d in out):
                    out.append({"path": p, "name": n})
    return out


def _sids_with_prev(sids):
    files = set(sids)
    for sid in sids:
        files.update((_meta(sid) or {}).get("prev", []))   # ältere Pfeile im selben Bild mitnehmen
    return sorted(files)


def export_sids(everything=False):
    if everything:
        return [s for s in sorted(os.listdir(TRAIN_DIR)) if not s.startswith("_") and (_meta(s) or {}).get("status") == "ok"] \
            if os.path.isdir(TRAIN_DIR) else []
    return pending()[0]


def _write_zip(path, sids):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:   # JPGs sind schon komprimiert
        z.writestr("bnb-export.json", json.dumps({"setup": SETUP, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                                                  "throws": len(sids)}, indent=1))
        for sid in _sids_with_prev(sids):
            d = os.path.join(TRAIN_DIR, sid)
            if os.path.isdir(d):
                for f in sorted(os.listdir(d)):
                    if not f.endswith(".tmp"):
                        z.write(os.path.join(d, f), f"{SAFE_SETUP}/{sid}/{f}")


def export_name():
    return f"BnB-Training_{SAFE_SETUP}_{time.strftime('%Y%m%d-%H%M%S')}.zip"


def export_zip(everything=False):
    """Für den Browser-Download: (temp-Pfad, Dateiname, sids) – als erledigt merken erst nach dem Senden."""
    sids = export_sids(everything)
    if not sids:
        raise RuntimeError("Keine fertig markierten Würfe")
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False); tmp.close()
    _write_zip(tmp.name, sids)
    return tmp.name, export_name(), sids


def export_to(dest=None, everything=False):
    """ZIP direkt auf den USB-Stick (oder EXPORT_DIR) schreiben. Rückgabe {sent, mb, path}."""
    with _lock:
        sids = export_sids(everything)
        if not sids:
            return {"sent": 0, "mb": 0, "path": None}
        if not dest:
            ds = drives()
            if not ds:
                raise RuntimeError("Kein USB-Stick gefunden – Stick einstecken oder „Als ZIP herunterladen“ nehmen")
            dest = ds[0]["path"]
        path = os.path.join(dest, export_name())
        n = 2
        while os.path.exists(path):
            path = os.path.join(dest, export_name()[:-4] + f"_{n}.zip"); n += 1
        _write_zip(path + ".part", sids)
        os.replace(path + ".part", path)
        if hasattr(os, "sync"):
            os.sync()   # Stick darf gleich abgezogen werden
        _mark_sent(sids)
        return {"sent": len(sids), "mb": round(os.path.getsize(path) / 1e6, 1), "path": path}


def find_models():
    """Modelle auf USB-Stick/EXPORT_DIR: BnB-Modell_*.zip oder tips.onnx (oberste Ebene + ein Unterordner), neueste zuerst."""
    found = []
    for d in drives():
        for root in [d["path"]] + [os.path.join(d["path"], n) for n in _listdir(d["path"]) if os.path.isdir(os.path.join(d["path"], n))]:
            for n in _listdir(root):
                if (n.startswith("BnB-Modell") and n.endswith(".zip")) or n == "tips.onnx":
                    p = os.path.join(root, n)
                    found.append({"path": p, "name": os.path.relpath(p, d["path"]), "drive": d["name"], "t": os.path.getmtime(p)})
    return sorted(found, key=lambda x: -x["t"])


def _listdir(p):
    try:
        return sorted(os.listdir(p))
    except OSError:
        return []


def _activate(tmp, info):
    """Geladenes Modell prüfen und aktivieren; altes als tips.prev.onnx behalten."""
    from . import tipnet
    try:
        tipnet.TipNet(tmp)   # lässt sich laden? sonst Fehler, altes bleibt
    except Exception as e:
        os.remove(tmp)
        raise RuntimeError("Datei ist kein gültiges Modell (.onnx aus dem Trainer erwartet)") from e
    cur, prev = os.path.join(MODEL_DIR, "tips.onnx"), os.path.join(MODEL_DIR, "tips.prev.onnx")
    if os.path.exists(cur):
        shutil.copyfile(cur, prev)
        if os.path.exists(os.path.join(MODEL_DIR, "model.json")):
            shutil.copyfile(os.path.join(MODEL_DIR, "model.json"), os.path.join(MODEL_DIR, "model.prev.json"))
    os.replace(tmp, cur)
    json.dump(info, open(os.path.join(MODEL_DIR, "model.json"), "w"))
    tipnet.reload()
    return info


def install_model_file(src, name=None):
    """Modell aus Datei: ZIP aus dem Trainer (tips.onnx + latest.json) oder nackte .onnx."""
    with _lock:
        os.makedirs(MODEL_DIR, exist_ok=True)
        tmp = os.path.join(MODEL_DIR, "tips.new.onnx")
        info = None
        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as z:
                onnx = [n for n in z.namelist() if n.lower().endswith(".onnx")]
                if not onnx:
                    raise RuntimeError("Im ZIP ist kein Modell (.onnx)")
                with z.open(sorted(onnx, key=lambda n: n.rsplit("/", 1)[-1] != "tips.onnx")[0]) as s, open(tmp, "wb") as d:
                    shutil.copyfileobj(s, d)
                js = [n for n in z.namelist() if n.rsplit("/", 1)[-1] in ("latest.json", "model.json")]
                if js:
                    try:
                        info = json.loads(z.read(js[0]))
                    except Exception:
                        pass
        else:
            shutil.copyfile(src, tmp)
        if not (info and info.get("version")):
            info = {"version": f"{name or os.path.basename(src)} · {time.strftime('%Y-%m-%d %H:%M')}"}
        return _activate(tmp, info)


PART_MB = float(os.environ.get("SYNC_PART_MB", 4))   # Pakete klein halten – manche Proxys brechen große Uploads ab


def _sample_mb(sid):
    d = os.path.join(TRAIN_DIR, sid)
    return sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d)) / 1e6 if os.path.isdir(d) else 0


def upload_training(progress=None):
    """Neue markierte Würfe in kleinen ZIP-Paketen hochladen; jedes fertige Paket wird sofort als erledigt gemerkt.
    Rückgabe {sent, mb, parts}."""
    global LAST_UPLOAD
    with _lock:
        ready, _ = pending()
        if not ready:
            return {"sent": 0, "mb": 0, "parts": 0}
        parts, cur, size = [], [], 0.0
        for sid in ready:   # Würfe zu Paketen bis PART_MB bündeln
            need = [sid] + [p for p in (_meta(sid) or {}).get("prev", [])]   # ältere Pfeile im Bild mitschicken
            mb = sum(_sample_mb(x) for x in need)
            if cur and size + mb > PART_MB:
                parts.append(cur); cur, size = [], 0.0
            cur.append(sid); size += mb
        if cur:
            parts.append(cur)
        r, pre = up_remote()
        if pre:
            r.mkdirs(pre)
        sent, total = 0, 0.0
        for i, part in enumerate(parts):
            files = set(part)
            for sid in part:
                files.update((_meta(sid) or {}).get("prev", []))
            tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False); tmp.close()
            with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_STORED) as z:   # JPGs sind schon komprimiert
                for sid in sorted(files):
                    d = os.path.join(TRAIN_DIR, sid)
                    if os.path.isdir(d):
                        for f in os.listdir(d):
                            z.write(os.path.join(d, f), f"{sid}/{f}")
            name = f"batch_{time.strftime('%Y%m%d-%H%M%S')}_{i + 1:03d}.zip"
            if not pre:
                name = f"{SETUP}__{name}"   # Ablage ist flach → Board-Name in den Dateinamen
            try:
                r.put_file(pre + name, tmp.name)
                total += os.path.getsize(tmp.name) / 1e6
            finally:
                os.remove(tmp.name)
            json.dump(sorted(_uploaded() | set(part)), open(UPLOADED, "w"))   # Fortschritt sichern
            sent += len(part)
            LAST_UPLOAD = time.time()
            if progress:
                progress(i + 1, len(parts))
        return {"sent": sent, "mb": round(total, 1), "parts": len(parts)}


LAST_UPLOAD = 0.0


def auto_upload_due():
    """Automatik: genug fertige Würfe oder lange nichts hochgeladen."""
    if not (AUTO_UPLOAD and (UP_LINK or URL)):
        return False
    n = len(pending()[0])
    return n >= AUTO_MIN or (n > 0 and time.time() - LAST_UPLOAD > 12 * 3600)


# ───────────── Darts-Rechner: Modell holen ─────────────

def local_model():
    try:
        return json.load(open(os.path.join(MODEL_DIR, "model.json")))
    except Exception:
        return {"version": "lokal" if os.path.exists(os.path.join(MODEL_DIR, "tips.onnx")) else None}


def remote_model():
    r, pre = model_remote()
    b = r.get(pre + "latest.json")
    return json.loads(b) if b else None


def install_model():
    """Neues Modell aus der Cloud laden, prüfen, altes als tips.prev.onnx behalten."""
    with _lock:
        info = remote_model()
        if not info:
            raise RuntimeError("Kein Modell veröffentlicht")
        os.makedirs(MODEL_DIR, exist_ok=True)
        tmp = os.path.join(MODEL_DIR, "tips.new.onnx")
        r, pre = model_remote()
        if not r.get(pre + "tips.onnx", tmp):
            raise RuntimeError("models/tips.onnx fehlt")
        return _activate(tmp, info)


def rollback_model():
    from . import tipnet
    cur, prev = os.path.join(MODEL_DIR, "tips.onnx"), os.path.join(MODEL_DIR, "tips.prev.onnx")
    if not os.path.exists(prev):
        raise RuntimeError("Kein vorheriges Modell vorhanden")
    os.replace(prev, cur)
    pj = os.path.join(MODEL_DIR, "model.prev.json")
    if os.path.exists(pj):
        os.replace(pj, os.path.join(MODEL_DIR, "model.json"))
    tipnet.reload()
    return local_model()


def status():
    ready, todo = pending()
    st = {"configured": configured(), "setup": SETUP, "ready": len(ready), "todo": todo,
          "uploaded": len(_uploaded()), "model": local_model(), "auto": AUTO_MODEL, "auto_upload": AUTO_UPLOAD,
          "mode": "Ablage-Link" if UP_LINK else ("Konto" if URL else None),
          "can_rollback": os.path.exists(os.path.join(MODEL_DIR, "tips.prev.onnx")),
          "drives": drives(), "drive_models": find_models()[:3]}
    return st


def auto_update(log=print):
    """Beim Start: neueres Modell automatisch holen (nur mit SYNC_AUTO_MODEL=1)."""
    if not (configured() and AUTO_MODEL):
        return
    try:
        rm, lm = remote_model(), local_model()
        if rm and rm.get("version") != lm.get("version"):
            install_model()
            log(f"Neues Pfeil-Modell installiert: {rm.get('version')}")
    except Exception as e:
        log(f"Modell-Update fehlgeschlagen: {e}")
