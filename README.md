# S-Log3 → Oppenheimer-Look

Gradet Sony-**S-Gamut3.Cine / S-Log3**-Footage (z. B. ZV-E1) nach **Rec.709 Gamma 2.4**.
Der Look ist düster und filmisch: Kodak-artige S-Kurve, schwere Schatten, weich
abrollende Lichter, entsättigte, warm-amberfarbene Hauttöne, Schatten leicht
Teal, Lichter leicht warm.

![Presets an einem synthetischen S-Log3-Testchart](docs/presets.jpg)

| Teil | Datei |
|---|---|
| Farbwissenschaft (S-Log3, Gamut-Matrix) | `slog3grade/colorscience.py` |
| Look (Tonkurve, Sättigung, Haut, Split-Toning) | `slog3grade/look.py` |
| LUT-Generator (.cube, 65 Punkte) | `slog3grade/lut.py` |
| **Parameter & Presets Light / Medium / Dark** | **`config/looks.toml`** |
| ffmpeg-Pipeline (LUT, Halation, Vignette, Korn, HW-Encoding, Proxy) | `slog3grade/pipeline.py` |
| Web-App (FastAPI) + Handy-Frontend | `slog3grade/webapp.py`, `slog3grade/static/index.html` |
| Testclip-Generator + Selbsttest | `tests/make_testclip.py`, `tests/test_all.py` |

---

## 1. Installation

Voraussetzungen: **Python 3.11+** und **ffmpeg** (inkl. `ffprobe`).

| System | ffmpeg installieren |
|---|---|
| macOS | `brew install ffmpeg` (enthält VideoToolbox) |
| Windows | `winget install Gyan.FFmpeg` |
| Linux | `sudo apt install ffmpeg` |

## 2. Web-App starten (ein Befehl)

```bash
./start.sh            # macOS / Linux
start.bat             # Windows
```

Beim ersten Start wird eine virtuelle Umgebung (`.venv`) angelegt, die
Abhängigkeiten installiert und die LUTs erzeugt. Danach erscheint:

```
  S-Log3 Oppenheimer Grader
  Encoder: videotoolbox
  Am Handy öffnen:  http://192.168.178.23:8000
  Lokal:            http://127.0.0.1:8000
```

Die angezeigte Adresse im Handybrowser öffnen (Handy und Rechner im selben WLAN).
Anderer Port: `./start.sh --port 8080`. Ohne Skript geht auch
`pip install -r requirements.txt && python -m slog3grade serve`.

**Ablauf am Handy:** Clips auswählen (mehrere möglich) → Light / Medium / Dark →
Filmkorn an/aus → H.264 oder H.265 → „graden“. Jeder Clip bekommt eine Karte mit
Fortschrittsbalken (Upload, dann Grading), danach eine Vorschau (540p) und den
Download-Button.

Technische Details:
- Upload in **8-MB-Chunks**, jeder Chunk wird direkt auf die Platte gestreamt
  (nichts landet komplett im RAM). Abgebrochene Chunks werden automatisch
  wiederholt.
- Ein Worker gradet nacheinander, während die nächsten Clips noch hochladen.
- Master und Vorschau entstehen in **einem** ffmpeg-Durchlauf (einmal dekodieren).
- Nach dem **vollständigen** Download werden Quelle, Master und Vorschau nach 30 s
  gelöscht. „Verwerfen“ löscht sofort. Was nie abgeholt wird, löscht ein
  Aufräumer nach 6 Stunden (`SLOG3_TTL_HOURS`).
- Speicherort: `work/` (`SLOG3_WORK_DIR`). Vor dem Upload wird geprüft, ob genug
  Platz frei ist (≈ 2,5 × Dateigröße).
- Ohne Login, nur fürs Heimnetz gedacht – nicht ins Internet freigeben.

## 3. Kommandozeile

```bash
python -m slog3grade lut                         # alle 6 LUTs (65er) nach luts/
python -m slog3grade grade C0001.MP4             # Medium, Halation + Vignette, H.264
python -m slog3grade grade C0001.MP4 --preset dark --grain --codec h265
python -m slog3grade grade C0001.MP4 --proxy     # schnelle 540p-Vorschau
python -m slog3grade grade C0001.MP4 --max-height 1080 --no-halation --no-vignette
python -m slog3grade info                        # Matrix und erkannter HW-Encoder
```

### Hardwarebeschleunigung

Die Pipeline testet beim Start mit einem echten Mini-Encode, was funktioniert:

| Rechner | Encoder | Dekodierung |
|---|---|---|
| Mac | `h264_videotoolbox` / `hevc_videotoolbox` (Bitrate ≈ 0,12 bit/Pixel) | `-hwaccel videotoolbox` |
| Nvidia | `h264_nvenc` / `hevc_nvenc` (CQ 19/20) | `-hwaccel cuda` |
| sonst | `libx264` CRF 17 / `libx265` CRF 18 | Software |

Kann die GPU die Datei nicht dekodieren (ZV-E1 4:2:2 10 Bit schaffen nicht alle
Nvidia-Karten), wiederholt die Pipeline den Lauf automatisch in Software.
Erzwingen: `--hw software|nvenc|videotoolbox`.

Exportformat: H.264 8 Bit 4:2:0 (spielt überall) bzw. H.265 10 Bit 4:2:0
(`hvc1`-Tag, spielt auf iPhone/Mac), getaggt als BT.709 / BT.709 / BT.709,
Video-Pegel, Audio AAC. Die Filterkette arbeitet durchgehend in 16-Bit-RGB.

**Filmkorn** macht Dateien deutlich größer (x264/x265 laufen dann mit
`-tune grain`, damit das Korn nicht weggeglättet wird).

---

## 4. Parameter anpassen

Alles steht in **`config/looks.toml`**: `[base]` gilt für alle Presets,
`[presets.light|medium|dark]` überschreibt einzelne Werte. Die Web-App erzeugt
die LUTs beim Start automatisch neu, wenn die Config neuer ist; sonst
`python -m slog3grade lut`.

| Parameter | Wirkung | Light / Medium / Dark |
|---|---|---|
| `slog3_gray_percent` | Wo liegt die Graukarte im Footage? Soll = 41 %. Bei ETTR (+1 EV, Grau ≈ 48 %) 48 eintragen → wird exakt kompensiert | 41 |
| `exposure_ev` | Belichtungs-Offset des Looks in Blenden | −0,10 / −0,30 / −0,45 |
| `contrast` | Steilheit der S-Kurve in den Mitten | 1,25 / 1,38 / 1,48 |
| `toe` | Wie schwer die Schatten werden | 0,014 / 0,022 / 0,030 |
| `mid_gray_out` | Ziel-Signal für 18 %-Grau (neutral ≈ 0,42) | 0,405 / 0,385 / 0,36 |
| `peak` | Schulter: > 1 = Lichter rollen weich und clippen erst spät | 1,04 / 1,03 / 1,02 |
| `black_point` | > 0 senkt den Schwarzpunkt (Crush), < 0 hebt ihn an (Fade) | 0,005 / 0,012 / 0,016 |
| `saturation` | Globale Sättigung | 0,80 / 0,75 / 0,70 |
| `skin_hue_shift`, `skin_saturation` | Hauttöne Richtung Amber drehen / weniger entsättigen | 6° / 1,12 |
| `shadow_hue`, `shadow_amount` | Split-Toning Schatten (192° = Teal) | 0,025 / 0,035 / 0,045 |
| `highlight_hue`, `highlight_amount` | Split-Toning Lichter (38° = Amber) | 0,020 / 0,028 / 0,032 |
| `temperature`, `highlight_desat` | Globale Wärme, Entsättigung der Lichter | 0,03 / 0,25 |
| `grain_strength`, `grain_size` | Filmkorn (nur ffmpeg) | 7 / 7 / 9, 1,6 |
| `halation_strength`, `_threshold`, `_radius` | Roter Glow um Spitzlichter (nur ffmpeg) | 0,12 / 0,18 / 0,22 |
| `vignette_strength` | Sanfte Vignette (nur ffmpeg) | 0,25 / 0,35 / 0,45 |

Hue-Werte sind HSV-Grad: 0 rot · 38 amber · 60 gelb · 120 grün · 180 cyan · 192 teal · 240 blau.

### Matrix und Kurve kurz erklärt

**S-Log3** (Sony-Formel, `colorscience.py`): 10-Bit-Codewert → Szenen-linear,
`lin = 10^((CV−420)/261.5)·0.19 − 0.01`, darunter ein linearer Toe.
Referenzpunkte: Schwarz = CV 95, **18 % Grau = CV 420 (41 %)**, 90 % Weiß = CV 598.
Die ZV-E1 schreibt Video-Pegel; ffmpeg und Resolve spreizen 64–940 auf 0–1,
daher rechnet `input_levels = "legal"` mit `CV = 64 + x·876` zurück.

**Gamut-Matrix:** S-Gamut3.Cine und Rec.709 haben beide den Weißpunkt D65, also
ist keine chromatische Adaption nötig. Die Matrix wird direkt aus den
Primärvalenzen berechnet: `M = XYZ→709 · SGamut3Cine→XYZ` und ergibt

```
[[ 1.6269 -0.5401 -0.0868]
 [-0.1785  1.4179 -0.2394]
 [-0.0444 -0.1959  1.2404]]
```

Sehr satte Farben (LEDs, Neon) werden dabei negativ. Statt hart zu clippen,
komprimiert `gamut_compress()` nur die äußersten 20 % des Gamuts weich
(Prinzip der ACES Reference Gamut Compression), Hauttöne bleiben unberührt.

**Tonkurve** (`look.py`): `f = peak·(x/(x+s))^contrast`, danach `f²/(f+toe)`.
`contrast` steuert die Mitten, `toe` die Schwere der Schatten, die Schulter
`x/(x+s)` rollt Lichter weich gegen `peak`. `s` wird automatisch gelöst, sodass
18 % Grau genau auf `mid_gray_out` landet. Helligkeit und Kontrast sind also
getrennt regelbar. Die Kurve wirkt pro Kanal wie die Farbschichten eines Films:
Helle Farben laufen von selbst Richtung Weiß, Schatten werden dichter. Danach
folgen (im Gamma-2.4-Signal) Sättigung, Hauttöne, Split-Toning und Schwarzpunkt.

---

## 5. DaVinci Resolve (kostenlose Version)

### 5.1 LUTs installieren

1. `python -m slog3grade lut` ausführen (oder einmal die Web-App starten).
   Im Ordner `luts/` liegen dann pro Preset zwei Dateien:
   - `Oppenheimer_<Preset>_SLog3SGamut3Cine_to_Rec709.cube`: **komplette
     Umwandlung** S-Log3 → Rec.709 mit Look (identisch zur Web-App)
   - `Oppenheimer_<Preset>_LookOnly_Rec709.cube`: **nur der Look**, für die
     Position hinter einer CST (Eingang Rec.709 Gamma 2.4)
2. In Resolve: *Project Settings → Color Management → Lookup Tables →
   **Open LUT Folder***, die `.cube`-Dateien hineinkopieren und **Update Lists**
   klicken.

### 5.2 Projekt-Einstellungen

- *Color Management → Color Science:* **DaVinci YRGB**
- *Timeline Color Space:* **Rec.709 Gamma 2.4**, *Output Color Space:* **Rec.709 Gamma 2.4**
- Clip-Attribute (Rechtsklick im Media Pool → *Clip Attributes*): *Data Levels* = **Auto** (ZV-E1 = Video-Pegel)

### 5.3 Node-Struktur (Variante A: CST → Primary/Kurven → Look-LUT → Effekte)

```
[01 CST] → [02 Primary] → [03 Kurven] → [04 LOOK-LUT] → [05 Halation] → [06 Vignette] → [07 Korn]
```

**Node 01: CST** (Effects → *Color Space Transform* auf den Node ziehen)

| Feld | Wert |
|---|---|
| Input Color Space | **Sony S-Gamut3.Cine** |
| Input Gamma | **Sony S-Log3** |
| Output Color Space | **Rec.709** |
| Output Gamma | **Gamma 2.4** |
| Tone Mapping Method | **DaVinci** |
| Gamut Mapping Method | **Saturation Compression** |
| Apply Forward/Inverse OOTF | aus (Standard) |

Die Look-only-LUT erwartet genau diese Einstellung (DaVinci-Tone-Mapping).

**Node 02: Primary:** Normalisieren auf neutral. Weißabgleich mit *Temp/Tint*
bzw. Pipette auf etwas Graues, Belichtung mit *Offset* oder *Gain*. Ziel: Haut
im Waveform bei ca. 50–65 %, nichts clippt. Der Look kommt erst danach.

**Node 03: Kurven:** Feinarbeit, z. B. *Custom Curves* für etwas mehr oder
weniger Kontrast und *Hue vs Hue* / *Hue vs Sat* für Hauttöne.

**Node 04: LOOK:** Rechtsklick auf den Node → *LUT* →
`Oppenheimer_Medium_LookOnly_Rec709`. **Stärke regeln:** Rechtsklick →
*Key* → *Key Output Gain* (z. B. 0,7 = 70 % Look). Alternativ andere Presets
(Light/Dark) testen.

**Node 05: Halation (kostenlos, manuell):**
1. Neuer Node nach dem Look → Rechtsklick → *Add Node → Add Layer*
   (Layer-Mixer). Composite Mode des Mixers: **Add** oder **Screen**.
2. Im unteren Layer-Node mit dem *Qualifier* (Luminanz) nur die Spitzlichter
   auswählen (ab ca. 80 %), Soft ca. 10.
3. Im *Blur*-Fenster den Radius auf ca. 0,7–0,8 stellen, *Gain* Rot hoch,
   Grün und Blau stark runter → rot-oranger Glow.
4. Stärke über die *Key Output Gain* dieses Nodes (0,2–0,4).

**Node 06: Vignette (kostenlos):** Power-Window *Kreis* über das Bild
ziehen, Softness hoch (≈ 30–50), **Invert**, dann Gain/Gamma leicht
runter (−5 bis −15 %).

**Node 07: Korn:** Das Resolve-FX *Film Grain* (wie auch *Halation*/*Glow*)
gibt es meist nur in Resolve Studio. Kostenlose Wege:
- **Fusion-Seite:** `MediaIn → Film Grain → MediaOut` (das Fusion-Tool
  *Film Grain* ist in der Gratisversion enthalten). Size ≈ 1,5, Strength ≈ 0,1–0,2.
- Oder einen Korn-Scan als Clip auf **V2** legen, Composite Mode **Overlay**,
  Opacity 20–40 %.
- Oder den fertigen Export einfach mit `python -m slog3grade grade … --grain`
  bzw. in der Web-App körnen.

### 5.4 Variante B: Ein-Node-Lösung (identisch zur Web-App)

Statt CST direkt die komplette LUT verwenden:

```
[01 Belichtung/WB in Log] → [02 LUT: Oppenheimer_Medium_SLog3SGamut3Cine_to_Rec709] → [03 Vignette …]
```

Korrekturen im Node **vor** der LUT wirken auf das Log-Signal: Nur *Offset*
(Belichtung, verschiebt in Log sauber um Blenden) und *Temp/Tint* verwenden,
keine Kurven. Das Ergebnis entspricht 1:1 dem der Web-App bzw. von ffmpeg.

### 5.5 Export (Deliver)

*Format* MP4/QuickTime, *Codec* H.264 oder H.265, *Color Space Tag* und
*Gamma Tag* auf **Same as Project** (Rec.709 / Gamma 2.4). Hinweis Mac:
QuickTime und Safari zeigen Rec.709 heller an als Resolve (Gamma-Shift). Zum
Prüfen ist VLC oder der Resolve-Viewer verlässlicher; alternativ beim Export
*Rec.709-A* als Gamma-Tag wählen.

---

## 6. Testen

```bash
python tests/test_all.py
```

Erzeugt einen synthetischen S-Log3-Clip (10 Bit 4:2:2 wie die ZV-E1, mit
Graustufen, Hauttönen, Farbfeldern und hellem Spitzlicht) und prüft:

- S-Log3-Referenzpunkte (CV 95 / 420 / 598) und Matrix gegen Sonys Werte
- Tonkurve monoton, Hauttöne warm, Dark dunkler als Medium
- `.cube`-Format
- ffmpeg-Ergebnis gegen die numpy-Formel (Abweichung < 1,5 von 255 Stufen)
- alle Optionen: Korn, Halation, Vignette, H.264/H.265, Proxy, Farb-Tags
- Web-App komplett: Chunk-Upload inkl. Wiederholung, Job, Vorschau mit
  Range-Requests (nötig für iOS), Download-Dateiname, automatisches Löschen

Eigener Testclip: `python tests/make_testclip.py test.mp4 --seconds 5 --width 3840`.

## 7. Fehlerbehebung

- **Handy erreicht die Adresse nicht:** Firewall des Rechners für Port 8000
  freigeben (macOS fragt beim ersten Start nach), beide Geräte im selben WLAN,
  kein Gast-WLAN.
- **Bild zu hell oder zu dunkel:** `slog3_gray_percent` an deine Belichtung
  anpassen (Graukarte im Waveform messen) oder `exposure_ev` ändern.
- **Hauttöne zu orange:** `skin_hue_shift` und `skin_saturation` senken.
- **Teal zu stark:** `shadow_amount` senken.
