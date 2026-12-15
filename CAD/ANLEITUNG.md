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
3. In FreeCAD: **Datei → Öffnen…** → `CAD/kirchenstream_gehaeuse.FCMacro`.
   Die Datei öffnet sich im Makro-Editor.
4. **Makro → Makro ausführen** (oder der grüne ▶-Knopf, oder `Strg+F6`).
5. Nach ein paar Sekunden erscheint das Modell. Gleichzeitig werden die Dateien in `CAD/export/` neu geschrieben.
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

### Maße im Modell ablesen

- **Schnellmessung:** Eine Kante anklicken, mit `Strg`+Klick eine zweite dazu nehmen. Neuere FreeCAD-Versionen zeigen Länge bzw. Abstand unten rechts in der Statusleiste.
- **Messwerkzeug:** **Werkzeuge → Messen** (Lineal-Symbol). Zwei Kanten oder Flächen anklicken, dann erscheint das Maß im Bild. Ein Kreis ergibt den Durchmesser.
- **Koordinaten:** Die Statusleiste zeigt die Position unter dem Mauszeiger. Der Nullpunkt ist die äußere hintere linke Unterkante der Box. Die Pi-Ecke (0,0) liegt bei **X = 11.9, Y = 3.9**, die Platinenoberseite bei **Z = 14.0**. Das Skript schreibt diese Werte nach jedem Lauf ins Ausgabefenster.
- Die grüne Pi-Attrappe ist stark vereinfacht. Miss an den Ausschnitten im Unterteil.

### Maße ändern

1. Im Makro-Editor ganz oben im Abschnitt `PARAMETER` die Zahl ändern, z. B. `TASTER_LOCH = 16.6`.
2. Speichern (`Strg+S`) und das Makro erneut ausführen. Das alte Modell wird dabei automatisch ersetzt.

Häufige Anpassungen:

| Problem | Variable |
|---|---|
| Taster sitzt zu stramm oder zu locker | `TASTER_LOCH` |
| Tastergewinde zu kurz für den Deckel | `DECKEL_DICKE` (z. B. 2.5) |
| Taster an anderer Stelle | `TASTER_POS = (x, y)` in Pi-Koordinaten, z. B. `(42.5, 69)` |
| Mutter passt nicht in die Tasche | `MUTTER_TASCHE_SW` (Abstand der flachen Seiten). Muss kleiner bleiben als das Eckmaß der Mutter, sonst dreht sie sich mit. |
| Anschluss sitzt nicht mittig im Ausschnitt | Liste `ANSCHLUESSE` (Position, Höhe, Größe) |
| Deckel klemmt im Unterteil | `LIPPE_SPIEL` |
| Abstandshalter sitzt zu stramm oder zu locker in der Lasche | `SW_HUELSE` |
| Schraube direkt ins Plastik statt Messing-Hülse | `LASCHE_GEWINDE = "direkt"` |
| Laschen an anderer Stelle | `LASCHE_Y` (Pi-Koordinaten) |
| Gehäuse höher oder niedriger | `LICHTE_HOEHE` (Platinenoberseite bis Deckel) |

---

## 2. Vor dem Drucken nachmessen (Schieblehre)

| Was messen | Erwartet | Variable |
|---|---|---|
| LAN / USB / USB: Mitte ab hinterer Platinenkante (HDMI-Seite) | 10.25 / 29.0 / 47.0 mm | `ANSCHLUESSE` |
| Taster: Gewindelänge unter dem Kragen | ≥ 3 mm + Mutter | `DECKEL_DICKE` |
| Taster: größter Durchmesser unter dem Deckel (Mutter) | ≤ 22 mm | `TASTER_KOERPER_D` |
| M2.5-Mutter: Abstand der flachen Seiten | 5.0 mm | `SW_MUTTER` |
| Abstandshalter M2.5x6 (innen/innen): Länge | 6 mm | `LASCHE_DICKE` |

---

## 3. Probestück drucken (empfohlen)

Drucke zuerst `export/probestueck.stl`. Daran testest du:

- **Großes Loch:** Taster einsetzen und die Mutter aufschrauben. Hält er fest und greift die Mutter?
- **Flacher Sockel:** M2.5-Mutter von unten in die Sechskant-Tasche drücken und einen Abstandshalter M2.5x6+6 von oben eindrehen. Die Mutter darf sich dabei nicht mitdrehen.
- **Wandstück + Lasche:** Einen Abstandshalter M2.5x6 (innen/innen) in das Sechskantloch der Lasche drücken. Dann eine M2.5x6-Schraube von außen durch das 3-mm-Loch der Wand in den Abstandshalter drehen.
- **Kleines Loch mit Senkung:** Sitzt der Schraubenkopf bündig?

Passt etwas nicht, Variable ändern, Skript neu ausführen und neu drucken.

---

## 4. Druckeinstellungen (PrusaSlicer)

- Material: **PETG**, Schichthöhe 0.2 mm
- 3 Perimeter (die Wände werden dann massiv), 20 % Infill
- **Keine Stützstrukturen nötig.** Unterteil und Deckel sind schon richtig herum ausgerichtet.
- Größe: Unterteil ca. 102 × 94 × 55 mm, Deckel ca. 102 × 88 × 18 mm (mit Laschen). Das passt auf jeden Drucker im Ohmlab, auch auf den Prusa MINI.

---

## 5. Zusammenbau

**Benötigt aus dem M2.5-Set:**

| Teil | Anzahl |
|---|---|
| Abstandshalter M2.5x6+6 (außen/innen) | 4 (für den Pi) |
| Abstandshalter M2.5x6 (innen/innen) | 2 (in den Deckellaschen) |
| Muttern M2.5 | 4 |
| Schrauben M2.5x6 | 6 (4 für den Pi, 2 für den Deckel) |

![Ohne Deckel](vorschau/ohne_deckel.png)

1. **Pi-Abstandshalter:** In die 4 Sechskant-Taschen unter dem Boden je eine Mutter drücken. Ein Klebestreifen hält sie fest, solange du die Box umdrehst. Dann von oben je einen **M2.5x6+6** eindrehen und mit einer Zange oder einem 5-mm-Schlüssel festziehen.
2. **Deckellaschen:** In jede der beiden Laschen unter dem Deckel einen Abstandshalter **M2.5x6 (innen/innen)** in das Sechskantloch drücken. Wenn er locker sitzt, mit einem Tropfen Sekundenkleber sichern.

   ![Deckel von unten](vorschau/deckel_unten.png)

3. **Pi vorbereiten:** Kühlkörper aufkleben und die microSD-Karte einstecken.
4. **Pi einsetzen:** Den Pi senkrecht einlegen, sodass die Buchsen zu den Ausschnitten zeigen. Dann mit 4 Schrauben auf den Abstandshaltern festschrauben.
5. **Taster:** Von oben in den Deckel stecken und von unten die Mutter aufschrauben. Die Litze anlöten und die Dupont-Stecker auf **Pin 5 (GPIO 3)** und **Pin 6 (GND)** stecken.
   Darauf achten, dass die Lötösen nichts Metallisches berühren, besonders nicht den Kühlkörper.
6. **Deckel:** Den Deckel aufsetzen, sodass die Laschen innen an der linken und rechten Wand anliegen. Dann von außen je eine **M2.5x6-Schraube** durch das kleine Loch in der Seitenwand in den Abstandshalter drehen.
7. **Gummifüße** (Ø 10 mm) in die 4 Vertiefungen unten kleben.
8. **Kabel:** Strom und HDMI hinten, LAN rechts. Die Kabel mit einem Kabelbinder durch die Öse hinten unten sichern.

> Die Laschen sitzen innen an den beiden kurzen Seiten, mittig in der oberen Reihe der Lüftungsschlitze.
> Dort fallen ein paar Schlitze weg, stattdessen ist ein 3-mm-Loch für die Schraube in der Wand.
> Beim Festziehen zieht die Schraube den Abstandshalter gegen die Wand und klemmt sie ein.
