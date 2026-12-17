"""Bulls'n'Bier · Trainer – drei Knöpfe: Importieren · Trainieren · Modell exportieren.

Lokal per USB-Stick: Darts-Rechner schreibt BnB-Training_<Board>_<zeit>.zip → hier importieren →
trainieren → BnB-Modell_<zeit>.zip auf den Stick → am Darts-Rechner „Vom Stick installieren“.
Nextcloud geht weiterhin, ist aber optional (unterer Bereich).

Start: Doppelklick auf BnB-Trainer.bat (Windows) bzw.  .venv/bin/python tools/trainer.py
Einstellungen landen in tools/trainer.json (nicht im Git).
"""
import csv, glob, json, os, queue, re, shutil, subprocess, sys, tempfile, threading, time, zipfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
from app.sync import Remote, drives  # noqa: E402

CFG = os.path.join(ROOT, "tools", "trainer.json")
REAL = os.path.join(ROOT, "tipdata_real")
HIST = os.path.join(ROOT, "tipdata", "history")
MODEL = os.path.join(ROOT, "data", "models", "tips.onnx")
DEF = {"render": r"C:\BnB_Render", "epochs": 30, "export": "", "url": "", "user": "", "pass": ""}


def load_cfg():
    try:
        return {**DEF, **json.load(open(CFG, encoding="utf-8"))}
    except Exception:
        return dict(DEF)


def run_dir():
    for d in (os.path.join("tipdata", "runs", "tips"), os.path.join("runs", "detect", "tipdata", "runs", "tips")):
        if os.path.exists(os.path.join(d, "weights", "best.pt")):
            return d
    return None


def best_map(d):
    """Beste mAP50-95 aus results.csv."""
    try:
        rows = list(csv.DictReader(open(os.path.join(d, "results.csv"))))
        key = next(k for k in rows[0] if "mAP50-95" in k)
        return round(max(float(r[key]) for r in rows), 3)
    except Exception:
        return None


class App:
    def __init__(self, root):
        self.root, self.cfg, self.q, self.busy, self.proc = root, load_cfg(), queue.Queue(), False, None
        root.title("Bulls'n'Bier · Trainer")
        root.geometry("880x720")
        f = ttk.Frame(root, padding=14); f.pack(fill="both", expand=True)
        self.v = {k: tk.StringVar(value=str(self.cfg[k])) for k in DEF}
        rows = [("Render-Ordner", "render"), ("Epochen", "epochs"), ("Modell exportieren nach", "export")]
        for i, (lbl, k) in enumerate(rows):
            ttk.Label(f, text=lbl).grid(row=i, column=0, sticky="w", pady=2)
            ttk.Entry(f, textvariable=self.v[k], width=80).grid(row=i, column=1, sticky="we", pady=2)
            if k in ("render", "export"):
                ttk.Button(f, text="…", width=3, command=lambda k=k: self.pick(k)).grid(row=i, column=2)
        f.columnconfigure(1, weight=1)
        b = ttk.Frame(f); b.grid(row=len(rows), column=0, columnspan=3, pady=12, sticky="we")
        self.btns = [ttk.Button(b, text="1 · Importieren", command=self.importer),
                     ttk.Button(b, text="2 · Trainieren", command=lambda: self.go(self.train)),
                     ttk.Button(b, text="3 · Modell exportieren", command=lambda: self.go(self.export))]
        for x in self.btns:
            x.pack(side="left", expand=True, fill="x", padx=4, ipady=8)
        self.stopb = ttk.Button(b, text="Abbrechen", command=self.cancel)
        self.stopb.pack(side="left", padx=4, ipady=8); self.stopb.state(["disabled"])
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.info = ttk.Label(f, text=""); self.info.grid(row=len(rows) + 1, column=0, columnspan=3, sticky="w")
        self.log = tk.Text(f, height=18, bg="#202020", fg="#DDF96A", font=("Consolas", 9))
        self.log.grid(row=len(rows) + 2, column=0, columnspan=3, sticky="nsew")
        f.rowconfigure(len(rows) + 2, weight=1)
        nc = ttk.LabelFrame(f, text="Nextcloud (optional)", padding=8)
        nc.grid(row=len(rows) + 3, column=0, columnspan=3, sticky="we", pady=(10, 0))
        for i, (lbl, k) in enumerate([("WebDAV-URL", "url"), ("Benutzer", "user"), ("App-Passwort", "pass")]):
            ttk.Label(nc, text=lbl).grid(row=i, column=0, sticky="w", pady=1)
            ttk.Entry(nc, textvariable=self.v[k], width=70, show="•" if k == "pass" else "").grid(row=i, column=1, sticky="we", pady=1)
        nc.columnconfigure(1, weight=1)
        cb = ttk.Frame(nc); cb.grid(row=3, column=0, columnspan=2, sticky="we", pady=(6, 0))
        self.btns += [ttk.Button(cb, text="Aus der Cloud holen", command=lambda: self.go(self.download)),
                      ttk.Button(cb, text="In die Cloud veröffentlichen", command=lambda: self.go(self.publish))]
        for x in self.btns[3:]:
            x.pack(side="left", expand=True, fill="x", padx=4)
        self.refresh(); root.after(200, self.pump)

    # ── Helfer ──
    def pick(self, k):
        d = filedialog.askdirectory(initialdir=self.v[k].get() or self.stick() or ROOT)
        if d:
            self.v[k].set(os.path.normpath(d))

    @staticmethod
    def stick():
        try:
            ds = drives()
            return ds[0]["path"] if ds else ""
        except Exception:
            return ""

    def save(self):
        self.cfg = {k: (int(v.get() or 30) if k == "epochs" else v.get().strip()) for k, v in self.v.items()}
        json.dump(self.cfg, open(CFG, "w", encoding="utf-8"), indent=1)

    def remote(self):
        if not self.cfg["url"]:
            raise RuntimeError("Cloud-Ordner fehlt")
        return Remote(self.cfg["url"], self.cfg["user"], self.cfg["pass"])

    def say(self, s):
        self.q.put(s.rstrip("\n") + "\n")

    def pump(self):
        while not self.q.empty():
            s = self.q.get()
            if s.startswith("\r"):
                self.log.delete("end-2l", "end-1l")
            self.log.insert("end", s.lstrip("\r")); self.log.see("end")
        self.root.after(200, self.pump)

    def refresh(self):
        n = sum("meta.json" in f for _, _, f in os.walk(REAL)) if os.path.isdir(REAL) else 0
        d = run_dir()
        self.info.config(text=f"Echte Würfe lokal: {n} · letztes Training: Genauigkeit {best_map(d) if d else '–'} · "
                              f"Modell: {'vorhanden' if os.path.exists(MODEL) else 'fehlt'}")

    def go(self, fn):
        if self.busy:
            return
        self.save(); self.busy = True
        for x in self.btns:
            x.state(["disabled"])

        def work():
            try:
                fn()
            except Exception as e:
                self.say(f"FEHLER: {e}")
                self.root.after(0, lambda: messagebox.showerror("Fehler", str(e)))
            finally:
                self.busy = False
                self.root.after(0, lambda: ([x.state(["!disabled"]) for x in self.btns], self.refresh()))
        threading.Thread(target=work, daemon=True).start()

    def cancel(self):
        """Laufendes Training samt Unterprozessen beenden."""
        p = self.proc
        if not p or p.poll() is not None:
            return
        self.say("Abbruch …")
        if sys.platform.startswith("win"):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            p.terminate()

    def close(self):
        if self.proc and self.proc.poll() is None:
            if not messagebox.askyesno("Training läuft", "Training abbrechen und schließen?"):
                return
            self.cancel()
        self.root.destroy()

    # ── 1 · Importieren (ZIP vom Darts-Rechner) ──
    def importer(self):
        if self.busy:
            return
        files = filedialog.askopenfilenames(title="Trainingsdaten vom Darts-Rechner (ZIP)", initialdir=self.stick() or ROOT,
                                            filetypes=[("ZIP", "*.zip"), ("Alle Dateien", "*.*")])
        if files:
            self.go(lambda: [self.import_zip(p) for p in files])

    def import_zip(self, path):
        """Würfe aus einem ZIP nach tipdata_real/<Board>/<wurf>/ – egal ob neues Export-ZIP, alte USB-Kopie (data/train/…)
        oder altes Cloud-Paket. Gleiche Würfe werden einfach überschrieben."""
        name = os.path.basename(path)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            setup = None
            if "bnb-export.json" in names:
                try:
                    setup = json.loads(z.read("bnb-export.json")).get("setup")
                except Exception:
                    pass
            if not setup and "__" in name:
                setup = name.split("__")[0]
            if not setup:
                m = re.match(r"BnB-Training_(.+)_\d{8}-\d{6}", name)
                setup = m.group(1) if m else None
            if not setup:   # alte USB-Kopie ohne Board-Namen → vorhandenen Ordner nehmen, wenn es genau einen gibt
                have = [d for d in os.listdir(REAL) if os.path.isdir(os.path.join(REAL, d))] if os.path.isdir(REAL) else []
                setup = have[0] if len(have) == 1 else "Board"
            setup = re.sub(r"[^A-Za-z0-9_-]+", "_", setup).strip("_") or "Board"
            sids = {n.rsplit("/", 2)[-2] for n in names if n.endswith("/meta.json") and "/" in n}
            dest = os.path.join(REAL, setup)
            new = sum(not os.path.isdir(os.path.join(dest, s)) for s in sids)
            for n in names:
                parts = n.split("/")
                if len(parts) < 2 or parts[-2] not in sids or not parts[-1] or parts[-1].startswith("_"):
                    continue
                if not re.fullmatch(r"[0-9-]+", parts[-2]) or not re.fullmatch(r"[A-Za-z0-9_.-]+", parts[-1]):
                    continue   # nur Wurf-Ordner mit Bildern/meta.json, nichts anderes entpacken
                os.makedirs(os.path.join(dest, parts[-2]), exist_ok=True)
                with z.open(n) as src, open(os.path.join(dest, parts[-2], parts[-1]), "wb") as dst:
                    shutil.copyfileobj(src, dst)
        ok = sum((json.load(open(os.path.join(dest, s, "meta.json"), encoding="utf-8")).get("status") == "ok")
                 for s in sids if os.path.exists(os.path.join(dest, s, "meta.json")))
        self.say(f"{name}: {len(sids)} Würfe ({new} neu, {ok} markiert) → tipdata_real\\{setup}")

    # ── 3 · Modell exportieren (für den USB-Stick) ──
    def export(self):
        if not os.path.exists(MODEL):
            raise RuntimeError("data/models/tips.onnx fehlt – erst trainieren")
        dest = self.cfg["export"] or self.stick()
        if not dest:
            raise RuntimeError("Zielordner fehlt – „Modell exportieren nach“ ausfüllen oder USB-Stick einstecken")
        os.makedirs(dest, exist_ok=True)
        d = run_dir()
        info = {"version": time.strftime("%Y-%m-%d %H:%M:%S"), "map": best_map(d) if d else None,
                "real": sum("meta.json" in f for _, _, f in os.walk(REAL)) if os.path.isdir(REAL) else 0}
        out = os.path.join(dest, f"BnB-Modell_{time.strftime('%Y%m%d-%H%M%S')}.zip")
        with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED) as z:
            z.write(MODEL, "tips.onnx")
            z.writestr("latest.json", json.dumps(info))
        os.replace(out + ".part", out)
        self.say(f"Exportiert: {out} ({os.path.getsize(out) / 1e6:.1f} MB · Genauigkeit {info['map']} · {info['real']} echte Würfe)")
        self.say("Am Darts-Rechner: Stick einstecken → Kameras › Trainingsdaten › „Vom Stick installieren“.")

    # ── Nextcloud: Herunterladen ──
    def download(self):
        r = self.remote()
        done_f = os.path.join(REAL, "_downloaded.json")
        os.makedirs(REAL, exist_ok=True)
        done = set(json.load(open(done_f))) if os.path.exists(done_f) else set()
        new = 0
        files = []   # (Board, Pfad in der Cloud) – Ordner train/<Board>/ oder flache Ablage train/<Board>__batch_….zip
        for e in r.ls("train"):
            if e.endswith(".zip"):
                files.append((e.split("__")[0] if "__" in e else "Board", f"train/{e}"))
            else:
                files += [(e, f"train/{e}/{z}") for z in r.ls(f"train/{e}") if z.endswith(".zip")]
        for setup, path in files:
                key = path[len("train/"):]
                if key in done:
                    continue
                self.say(f"↓ {key}")
                tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False); tmp.close()
                r.get(path, tmp.name)
                with zipfile.ZipFile(tmp.name) as zf:
                    zf.extractall(os.path.join(REAL, setup))
                os.remove(tmp.name)
                done.add(key); new += 1
                json.dump(sorted(done), open(done_f, "w"))
        self.say(f"Fertig: {new} neue Pakete." if new else "Nichts Neues in der Cloud.")

    # ── 2 · Trainieren ──
    def train(self):
        d = run_dir()
        os.makedirs(HIST, exist_ok=True)
        base = "yolo11n.pt"
        if d:   # bisheriges Modell sichern und darauf aufbauen (Feinschliff statt von vorn)
            base = os.path.join(HIST, f"best_{time.strftime('%Y%m%d-%H%M')}.pt")
            shutil.copyfile(os.path.join(d, "weights", "best.pt"), base)
            self.say(f"Basis: {os.path.relpath(base)} (Genauigkeit bisher {best_map(d)})")
        cmd = [sys.executable, "-u", os.path.join("tools", "train_tips.py"), "--model", base, "--epochs", str(self.cfg["epochs"])]
        if self.cfg["render"] and os.path.isdir(self.cfg["render"]):
            cmd += ["--render", self.cfg["render"]]
        for p in sorted(glob.glob(os.path.join(REAL, "*"))):
            if os.path.isdir(p):
                cmd += ["--app", p]
        self.say("> " + " ".join(cmd[2:]))
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        p = self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.root.after(0, lambda: self.stopb.state(["!disabled"]))
        buf = b""
        while True:
            ch = p.stdout.read(1)
            if not ch:
                break
            if ch in b"\r\n":
                if buf.strip():
                    self.say(("\r" if ch == b"\r" else "") + buf.decode("utf-8", "replace"))
                buf = b""
            else:
                buf += ch
        rc = p.wait()
        self.proc = None
        self.root.after(0, lambda: self.stopb.state(["disabled"]))
        if rc != 0:
            raise RuntimeError("Training abgebrochen – siehe Log")
        self.say(f"Training fertig · Genauigkeit {best_map(run_dir())}")

    # ── Nextcloud: Veröffentlichen ──
    def publish(self):
        if not os.path.exists(MODEL):
            raise RuntimeError("data/models/tips.onnx fehlt – erst trainieren")
        r = self.remote()
        old = r.get("models/latest.json")
        old = json.loads(old) if old else {}
        d = run_dir()
        info = {"version": time.strftime("%Y-%m-%d %H:%M:%S"), "map": best_map(d) if d else None,
                "real": sum("meta.json" in f for _, _, f in os.walk(REAL)) if os.path.isdir(REAL) else 0}
        ok = []
        self.root.after(0, lambda: ok.append(messagebox.askyesno(
            "Veröffentlichen?", f"Neu:  Genauigkeit {info['map']} · {info['real']} echte Würfe\n"
                                f"Cloud: {old.get('version', '–')} · Genauigkeit {old.get('map', '–')}\n\nNeues Modell hochladen?")))
        while not ok:
            time.sleep(0.1)
        if not ok[0]:
            return self.say("Abgebrochen.")
        self.say("Ordner prüfen …")
        r.mkdirs("models/archiv")
        if old and "tips.onnx" in r.ls("models"):   # Vorgänger in der Cloud aufheben (serverseitig kopieren)
            name = f"models/archiv/tips_{str(old.get('version', 'alt')).replace(':', '').replace(' ', '_')}.onnx"
            self.say(f"Altes Modell → {name}")
            try:
                r.copy("models/tips.onnx", name)
            except Exception as e:
                self.say(f"  Archivieren übersprungen: {e}")
        self.say(f"Lade tips.onnx hoch ({os.path.getsize(MODEL) / 1e6:.1f} MB) …")
        r.put_file("models/tips.onnx", MODEL)
        self.say("Schreibe latest.json …")
        r.put_bytes("models/latest.json", json.dumps(info).encode())
        self.say(f"Veröffentlicht: {info['version']} – am Darts-Rechner unter Kameras › Trainingsdaten installieren.")


if __name__ == "__main__":
    tk_root = tk.Tk()
    App(tk_root)
    tk_root.mainloop()
