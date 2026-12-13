# Gehäuse – Kurzanleitung

Dateien in diesem Ordner:

| Datei | Inhalt |
|---|---|
| `kirchenstream_gehaeuse.FCMacro` | Das FreeCAD-Skript. Alle Maße stehen oben als Variablen. |
| `export/gehaeuse_unterteil.stl` | Unterteil, fertig ausgerichtet zum Drucken |
| `export/gehaeuse_deckel.stl` | Deckel, schon umgedreht (Oberseite liegt auf dem Druckbett) |
| `export/probestueck.stl` | Kleines Teststück, ca. 15 min Druckzeit |
| `export/*.step` | Dieselben Teile als CAD-Austauschformat |
| `vorschau/*.png` | Bilder des Modells |

> Willst du nichts ändern, kannst du die STL-Dateien aus `export/` direkt drucken.
> FreeCAD brauchst du nur, wenn du Maße anpassen willst.

![Gesamtansicht](vorschau/gesamt.png)

---

## 1. Skript in FreeCAD ausführen

1. FreeCAD von **freecad.org** installieren (aktuelle Version).
2. Dieses Repository herunterladen: auf GitHub den Branch `claude/gifted-brown-mdx46n` wählen, dann **Code → Download ZIP** und entpacken.
3. In FreeCAD: **Datei → Öffnen…** → `cad/kirchenstream_gehaeuse.FCMacro`.
   Die Datei öffnet sich im Makro-Editor.
4. **Makro → Makro ausführen** (oder der grüne ▶-Knopf, oder `Strg+F6`).
5. Nach ein paar Sekunden erscheint das Modell. Gleichzeitig werden die Dateien in `cad/export/` neu geschrieben.
6. **Ansicht → Paneele → Ausgabefenster** einschalten. Dort stehen die Außenmaße und das Ergebnis der Kollisionsprüfung.
   Steht dort `Prüfung: alles in Ordnung`, passt alles. Sonst steht dort eine **WARNUNG** mit der Erklärung.

### Im 3D-Fenster umsehen

| Was | Wie |
|---|---|
| Zoomen | Mausrad |
| Ansicht drehen | Würfel oben rechts anklicken oder ziehen |
| Feste Ansichten | `0` schräg · `1` vorne · `2` oben · `3` rechts · `4` hinten |
| Alles einpassen | `V`, dann `F` |
| Teil ein-/ausblenden | Teil links im Baum anklicken, dann `Leertaste` |

Die FreeCAD-Ansicht **„vorne“ (`1`) zeigt die Anschlussseite**, also die Rückseite der Box, die zum Fernseher zeigt.
Die Seite mit dem Taster, die zum Benutzer zeigt, siehst du mit `4`.

Im Baum findest du: **Unterteil**, **Deckel** (halbdurchsichtig), **Pi_Attrappe** (grün), **Abstandshalter** (gold), **Taster_Attrappe** (rot) und **Probestueck** (zunächst ausgeblendet).
Nur Unterteil, Deckel und Probestück werden exportiert. Die anderen Teile dienen nur zur Kontrolle.

### Maße ändern

1. Im Makro-Editor ganz oben im Abschnitt `PARAMETER` die Zahl ändern, z. B. `TASTER_LOCH = 16.6`.
2. Speichern (`Strg+S`) und das Makro erneut ausführen. Das alte Modell wird dabei automatisch ersetzt.

Häufige Anpassungen:

| Problem | Variable |
|---|---|
| Taster sitzt zu stramm oder zu locker | `TASTER_LOCH` |
| Tastergewinde zu kurz für den Deckel | `DECKEL_DICKE` (z. B. 2.5) |
| Taster an anderer Stelle | `TASTER_POS = (x, y)` in Pi-Koordinaten, z. B. `(42.5, 69)` |
| Mutter passt nicht in die Tasche | `MUTTER_SPIEL` |
| Anschluss sitzt nicht mittig im Ausschnitt | Liste `ANSCHLUESSE` (Position, Höhe, Größe) |
| Deckel klemmt im Unterteil | `LIPPE_SPIEL` |
| Andere Abstandshalter in der Säule | `SAEULE = [15, 15, 12, 6]`. Die Gehäusehöhe rechnet sich automatisch daraus. |

---

## 2. Vor dem Drucken nachmessen (Schieblehre)

| Was messen | Erwartet | Variable |
|---|---|---|
| LAN / USB / USB: Mitte ab hinterer Platinenkante (HDMI-Seite) | 10.25 / 29.0 / 47.0 mm | `ANSCHLUESSE` |
| Taster: Gewindelänge unter dem Kragen | ≥ 3 mm + Mutter | `DECKEL_DICKE` |
| Taster: größter Durchmesser unter dem Deckel (Mutter) | ≤ 22 mm | `TASTER_KOERPER_D` |
| Säule zusammengeschraubt: Länge ohne Gewindezapfen | 48 mm | `SAEULE` / `KLEMMSPALT` |

---

## 3. Probestück drucken (empfohlen)

Drucke zuerst `export/probestueck.stl`. Daran testest du:

- **Großes Loch:** Taster einsetzen und die Mutter aufschrauben. Hält er fest und greift die Mutter?
- **Sockel:** M2.5-Mutter von unten in die Sechskant-Tasche drücken und einen Abstandshalter M2.5x6+6 von oben eindrehen.
- **Kleines Loch mit Senkung:** Sitzt der Schraubenkopf bündig?

Passt etwas nicht, Variable ändern, Skript neu ausführen und neu drucken.

---

## 4. Druckeinstellungen (PrusaSlicer)

- Material: **PETG**, Schichthöhe 0.2 mm
- 3 Perimeter (die Wände werden dann massiv), 20 % Infill
- **Keine Stützstrukturen nötig.** Unterteil und Deckel sind schon richtig herum ausgerichtet.
- Größe: Unterteil ca. 101 × 94 × 55 mm, Deckel ca. 101 × 88 × 6 mm. Das passt auf jeden Drucker im Ohmlab, auch auf den Prusa MINI.

---

## 5. Zusammenbau

**Benötigt aus dem M2.5-Set:**

| Teil | Anzahl |
|---|---|
| Abstandshalter M2.5x6+6 | 7 (4 für den Pi, 3 für die Säulen) |
| Abstandshalter M2.5x15+6 | 6 |
| Abstandshalter M2.5x12+6 | 3 |
| Muttern M2.5 | 7 |
| Schrauben M2.5x5 oder x6 | 7 (4 für den Pi, 3 für den Deckel) |

![Ohne Deckel](vorschau/ohne_deckel.png)

1. **Pi-Abstandshalter:** In die 4 Sechskant-Taschen unter dem Boden je eine Mutter drücken. Ein Klebestreifen hält sie fest, solange du die Box umdrehst. Dann von oben je einen **M2.5x6+6** eindrehen und mit einer Zange oder einem 5-mm-Schlüssel festziehen.
2. **Säulen** (3 Stück: hinten-links, vorne-links, vorne-rechts): Erst außerhalb der Box zusammenschrauben, von unten nach oben **15+6 → 15+6 → 12+6 → 6+6**. Dann wie in Schritt 1 in die Ecksockel schrauben, mit der Mutter von unten. Zum Festziehen die ganze Säule drehen.
3. **Pi vorbereiten:** Kühlkörper aufkleben und die microSD-Karte einstecken.
4. **Pi einsetzen:** Den Pi senkrecht einlegen, sodass die Buchsen zu den Ausschnitten zeigen. Dann mit 4 Schrauben auf den Abstandshaltern festschrauben.
5. **Taster:** Von oben in den Deckel stecken und von unten die Mutter aufschrauben. Die Litze anlöten und die Dupont-Stecker auf **Pin 5 (GPIO 3)** und **Pin 6 (GND)** stecken.
   Darauf achten, dass die Lötösen nichts Metallisches berühren, besonders nicht den Kühlkörper.
6. **Deckel:** Den Zentrierrand in die Box setzen und mit 3 Schrauben in den Säulen festschrauben.
7. **Gummifüße** (Ø 10 mm) in die 4 Vertiefungen unten kleben.
8. **Kabel:** Strom und HDMI hinten, LAN rechts. Die Kabel mit einem Kabelbinder durch die Öse hinten unten sichern.

> Warum nur 3 Schrauben? In der hinteren rechten Ecke stoßen die HDMI-Seite und die
> USB/LAN-Seite des Pi direkt aneinander. Dort ist kein Platz für eine Säule.
> Der Deckel wird an dieser Ecke durch seinen umlaufenden Rand gehalten. Weil der
> Taster von oben gedrückt wird, liegt der Deckel immer fest auf den Wänden auf.
