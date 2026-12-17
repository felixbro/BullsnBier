# Pfeil-Netz trainieren & verbessern

```
Darts-Rechner ── BnB-Training_<Board>_<zeit>.zip ──▶ USB-Stick ──▶ Trainer: 1 · Importieren
      ▲                                                                    │ 2 · Trainieren
      └── Vom Stick installieren ◀── USB-Stick ◀── BnB-Modell_<zeit>.zip ◀─ 3 · Modell exportieren
```

Alles läuft lokal über Dateien – kein Cloud-Konto nötig. (Nextcloud geht weiterhin, siehe unten.)

## Darts-Rechner: Trainingsdaten exportieren

Im Browser **Kameras › Trainingsdaten**, Kasten **Weitergeben**:

- Würfe markieren (korrigierte/unerkannte zuerst, auch am Handy unter `/mark`).
- USB-Stick einstecken → **Auf USB-Stick**. Die App erkennt den Stick selbst (Linux `/media/<benutzer>/…`, Windows Wechseldatenträger).
- Ohne Stick: **Als ZIP herunterladen** (z. B. vom Handy oder Laptop im selben Netz).
- Mitgeschickt werden nur fertig markierte Würfe, jeweils nur die neuen. Haken **alle markierten Würfe** schickt alles noch einmal.

Terminal:
```bash
cd ~/BullsnBier
.venv/bin/python run.py --export-train                 # auf den USB-Stick
.venv/bin/python run.py --export-train ~/Schreibtisch   # in einen Ordner
.venv/bin/python run.py --export-train --all           # alle markierten, nicht nur neue
```

Fester Zielordner statt Stick (z. B. Syncthing- oder NAS-Ordner): `EXPORT_DIR=/pfad` in `config.env`.

## Trainings-Rechner (Windows)

Einmal einrichten:

```powershell
cd $HOME\Desktop\BullsnBier
git pull
.\.venv\Scripts\pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124
.\.venv\Scripts\pip install ultralytics onnx onnxslim
```

Start: **`BnB-Trainer.bat`** doppelklicken, Render-Ordner eintragen.

| Knopf | macht |
|---|---|
| 1 · Importieren | ZIP(s) vom Stick wählen → `tipdata_real\<Board>\`. Geht auch mit alten USB-Kopien (`data/train/…`) und alten Cloud-Paketen. Doppelte Würfe werden überschrieben, nicht verdoppelt. |
| 2 · Trainieren | Renders + echte Würfe (×3 gewichtet), baut auf dem letzten Modell auf → `data\models\tips.onnx` |
| 3 · Modell exportieren | schreibt `BnB-Modell_<zeit>.zip` (Modell + Version + Genauigkeit) nach „Modell exportieren nach“ – leer = erster USB-Stick |

## Darts-Rechner: Modell installieren

Stick mit `BnB-Modell_….zip` einstecken → **Kameras › Trainingsdaten › Vom Stick installieren**.
Oder **Modell-Datei wählen …** (ZIP aus dem Trainer oder eine nackte `tips.onnx`).

Die App prüft das Modell vor dem Umschalten; lässt es sich nicht laden, bleibt das alte aktiv. Das vorherige bleibt als `tips.prev.onnx` und ist mit **Altes Modell** zurückzuholen.

Terminal:
```bash
.venv/bin/python run.py --install-model /media/$USER/STICK/BnB-Modell_….zip
sudo systemctl restart dartcam
```

Ohne Oberfläche (Trainings-Rechner):

```powershell
.\.venv\Scripts\python tools\train_tips.py --render C:\BnB_Render --app tipdata_real\Buschi --model tipdata\history\best_….pt --epochs 30
.\.venv\Scripts\python tools\train_tips.py --resume      # nach Strg+C
.\.venv\Scripts\python tools\train_tips.py --export      # nur ONNX erzeugen
```

## Optional: Nextcloud statt USB-Stick

Wenn die `SYNC_…`-Einträge in `config.env` gesetzt sind, zeigt der Kasten zusätzlich **Hochladen** und **Cloud-Modell installieren**; im Trainer gibt es unten „Nextcloud (optional)“ mit **Aus der Cloud holen** / **In die Cloud veröffentlichen**.

Nextcloud: `BullsnBier-Sync/train` → Teilen › Link › **Dateiablage (nur Hochladen)** + Passwort ·
`BullsnBier-Sync/models` → Teilen › Link › **Nur lesen** + Passwort

```ini
SYNC_UPLOAD_LINK=https://cloud.example.de/s/AbCdEf
SYNC_UPLOAD_PASS=geheim1
SYNC_MODEL_LINK=https://cloud.example.de/s/GhIjKl
SYNC_MODEL_PASS=geheim2
SETUP_NAME=Buschi
SYNC_AUTO_UPLOAD=0         # 1 = markierte Würfe selbst hochladen (nie während eines Spiels)
SYNC_PART_MB=4             # Paketgröße beim Hochladen
```

Im Trainer die WebDAV-Adresse des Ordners `BullsnBier-Sync` (Konto + App-Passwort) eintragen.

## Trainingsmodus mit Autodarts (Linux)

Bulls'n'Bier gibt die Kameras an Autodarts weiter und vergleicht jeden Wurf. Einig → Trainingsbild automatisch markiert. Uneinig → Kameras › Trainingsdaten: **Autodarts stimmt** / **BnB stimmt** / selbst anklicken.

```bash
cd ~/BullsnBier && git pull
bash tools/autodarts-setup.sh          # virtuelle Kameras /dev/video10-12, Recht für Autodarts-Dienst
sudo systemctl restart dartcam
```

1. Kameras › Trainingsdaten › **Trainingsmodus** an
2. `http://localhost:3180` → Kameras **BnB Cam 1–3** wählen → in Autodarts kalibrieren (einmalig)
3. Spielen. Nach ~12 einigen Würfen ist die Umrechnung gelernt (Anzeige „gelernt ± x mm“).

Prüfen:
```bash
curl -s http://localhost:3180/api/state | python3 -m json.tool
journalctl -u dartcam -f | grep -i "autodarts\|proxy"
```

Optionen in `config.env`: `AD_URL`, `AD_PROXY_DEVS`, `AD_AGREE_MM=4`, `AD_TRUST_SOLO=0`, `AD_MANAGE=1`.

## Markieren am Handy

`http://<darts-pc>:8090/mark` (oder Fernbedienung → **Pfeile markieren**)

- Tippen = Kreuz springt · Ziehen = Kreuz bewegt sich langsam (Fein/Mittel/Grob), Lupe zeigt 5× vergrößert
- Zuerst kommen nur Würfe zum Prüfen (Autodarts uneinig, nicht erkannt, korrigiert) · Haken „auch automatisch erkannte“ für alle

## C4D-Szene aus den Kamerabildern (Kameras + Board-Textur)

```bash
python tools/c4d_scene.py bullsnbier-snapshot.zip          # Snapshot aus der App (Kameras › Snapshot)
python tools/c4d_scene.py ordner --init klicks.json        # nur Bilder: Startpunkte von Hand
```
→ `c4d_szene/c4d_bullsnbier_szene.py` (Textur eingebettet) · `board_textur.jpg` · `calibration.json` · `kontrolle.jpg`
