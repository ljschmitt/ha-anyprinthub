# AnyPrintHub Camera · separate Rust-Simulation

Dieser experimentelle Empfänger simuliert den Videoweg für Kobra 3 und Kobra X **ab dem bereits entschlüsselten H.264-Einzelbild**. Er öffnet keine Kamera, verbindet sich mit keinem Anbieter und hat keinen Zugriff auf die HA-Konfiguration. Der Code läuft separat von AnyPrintHub und ist im Integrations-ZIP nicht enthalten.

## Was die Simulation prüft

- Beim Bauen erzeugt FFmpeg zwei verschiedene, stumme Testmuster mit 640 × 360 Pixeln, 15 Bildern/s, H.264 Baseline und einer Zielrate von je 600 kbit/s. Ausschließlich diese synthetischen Testdaten werden eingebettet.
- Die Testseite fragt nach dem Startklick über HTTP den lokalen Status ab. Der simulierte Empfang beginnt erst bei einem Stream-Abruf. Jede Kamera hat einen eigenen Takt. Der Empfänger wandelt die NAL-Einheiten aus Annex B in längenpräfixierte Daten um und verpackt jeweils eine Sekunde als fragmentiertes MP4. Bilddekodierung und Darstellung übernimmt der Browser über Media Source Extensions. Im Empfänger läuft weder FFmpeg noch ein Browser.
- Bis zu vier Zuschauer insgesamt teilen sich je Kamera die aktuelle Ausgabe. Der Sender hält nur das letzte vollständige Fragment und die laufende Gruppe im Speicher. Langsame Leser überspringen Fragmente. Wenn der HTTP-Server zehn Sekunden lang keine weiteren Daten anfordern kann, trennt er die Verbindung. Nach dem letzten Zuschauer endet die Verarbeitung dieser Kamera.
- Stopp, Modellwechsel, ausgeblendeter Tab und Verlassen der Seite beenden den Abruf. Bei HTTPS zeigt die Simulation nur den Hinweis auf den direkten Pfad. Sie lädt dafür kein SDK und löst keinen Auftrag aus.

## Lokal nachstellen

Im Ordner `addons/anyprinthub_camera` mit Rust/Cargo, FFmpeg mit libx264 und Python ab 3.11 ausführen. Für die Messung wird `psutil` benötigt, für die Funktionstests Playwright mit Chromium. Die Python-Befehle können in getrennten virtuellen Umgebungen laufen.

```sh
cargo build --locked --release
cargo test --locked --release
python test_simulation.py -v
python benchmark.py --seconds 45
```

Für die manuelle Vorschau `cargo run --locked --release` ausführen und die angezeigte lokale Adresse öffnen. Ohne Parameter lauscht der Prozess nur auf Loopback. Mit Strg+C beenden. Der Chromium-Test löst eine reservierte Testdomain ausschließlich auf Loopback auf und prüft, dass der Browser tatsächlich keinen sicheren Kontext und kein `crypto.subtle` hat.

## Lokale Messung

Windows x64, optimierter Rust-Build, vier aufeinanderfolgende Messfenster von je rund 45 Sekunden im selben Prozess. Nach einer Sekunde Vorlauf erfasst das Skript die CPU-Zeit im Benutzer- und Kernelmodus und alle 100 ms den residenten Arbeitsspeicher (RSS). Der Höchstwert ist das Maximum der Stichproben. Die Lastgeneratoren und der Browser sind separat. 100 % CPU entspricht einem ausgelasteten logischen Kern.

| Phase | CPU-Zeit | CPU | RSS Mittel | RSS max. | Fragmente Kobra 3 / X |
| --- | ---: | ---: | ---: | ---: | ---: |
| Leerlauf | 0 ms | 0,000 % | 7,60 MiB | 7,60 MiB | 0 / 0 |
| Kobra 3 | 46,88 ms | 0,104 % | 7,90 MiB | 7,90 MiB | 45 / 0 |
| Beide Kameras | 62,50 ms | 0,139 % | 8,13 MiB | 8,19 MiB | 45 / 45 |
| Nach dem Schließen | 0 ms | 0,000 % | 7,89 MiB | 7,91 MiB | 0 / 0 |

Die Windows-CPU-Zeit stieg in diesem Lauf in Schritten von rund 15,6 ms. Null bedeutet hier unterhalb der Auflösung. Der zusätzliche Prozesszähler ergab bei einer bzw. zwei Kameras 2,58 und 3,35 Millionen CPU-Zyklen pro Sekunde. Die Werte sind eine einzelne lokale Messreihe. Sie erlauben keine Hochrechnung auf den vollständigen Empfang am Raspberry Pi.

## Grenzen

Die feste Bildrate, das Schlüsselframe-Intervall, das Initialisierungssegment und die Bildgrößen gelten nur für die eingebauten Muster. Der Parser ist für diese Testdaten ausgelegt. Vor einer realen Anbindung sind unter anderem Format, Zeitstempel, verlorene Bilder, Wechsel der Videoparameter und Sitzungsende mit dem Agora-Server-SDK zu prüfen. Der Aufwand für SDK, Netzwerkempfang und Entschlüsselung fehlt in der Messung.

Das [installierbare Add-on](README.md) verwendet einen eigenen Empfänger mit nativem SDK und FFmpeg. Die obigen Messwerte beziehen sich ausschließlich auf das separate Rust-Testprogramm.
