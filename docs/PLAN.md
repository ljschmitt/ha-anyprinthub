# AnyPrintHub V2 – Entwicklungsplan

**Ziel ist die vollständige Ablösung von V1.** AnyPrintHub übernimmt alle unterstützten Modelle, alle Steuerungsfunktionen und mindestens den gesamten Funktionsumfang von V1. Die [Migrationsmatrix](MIGRATION.md) hält die Abnahme je Bereich fest. Eigenständige Cloud-Kommunikation, Authentifizierung, Sitzungsverwaltung und MQTT über TLS haben Vorrang vor weiterem UI-Ausbau. Ein Installationspaket enthält Integration, Dashboard-Card und Editor.

| Festlegung | Wert |
| --- | --- |
| Projekt | [ha-anyprinthub](https://github.com/ljschmitt/ha-anyprinthub) |
| HA-Domain und Card | `anyprinthub` und `custom:anyprinthub-card` |
| Untertitel | Deine Anycubic-Drucker in Home Assistant · Your Anycubic printers in Home Assistant |
| Ausgangsstand vom 31.12.2026 | `2.0.0-alpha.1` auf `feature/standalone-v2`, Commit `faf9ba5` |

## Geplanter Beta-Zweig

Die Migration läuft auf `feature/anyprinthub-v2-migration`. Für geprüfte Zwischenstände ist ein separater Zweig `beta` vorgesehen. Vor der ersten Übernahme müssen die zugehörigen Tests, die Paketprüfung samt Datenschutzkontrolle und die dokumentierte Geräteprüfung vorliegen. Die Paketkennung im Header unterscheidet Teststände innerhalb derselben Alpha-Version. Korrekturen aus der Beta werden in den Entwicklungszweig übernommen. Ein stabiler Stand geht nach Abnahme über einen separaten PR nach `master`. Branchanlage und Veröffentlichung sind eigene Schritte.

## Architekturentscheidungen

- Das frühere Beobachterkonzept (`cdac9f5`) ist abgelöst. Installation, Laufzeit, Anmeldung, Fehlerbehebung und Updates müssen ohne V1 funktionieren. Die Migration von Einstellungen, Entitäten und Dashboards braucht eine ausdrücklich ausgelöste Zuordnung mit Rückweg. Derzeit bleiben V1-Einträge unverändert.
- Der HA-Eintrag besitzt genau ein Konto. Sitzungen, MQTT-Worker, Druckerrouten, Aufträge und Wartezeiten sind getrennt. Nur eine erfolgreiche Kontoprüfung erlaubt den Wechsel des Sitzungstokens. Keine Passwörter oder Anwendungsgeheimnisse in Code, Protokollen oder Paketen.
- HTTPS übernimmt Cloud-Abfragen und explizite Aufträge. MQTT übernimmt Echtzeitberichte mit geprüfter TLS-Kette und bestätigten Abos. Cloud-Abfragen sichern den Betrieb bei einem MQTT-Ausfall. MQTT bleibt Bestandteil der Abnahme. Blockierte Funktionen behalten ihren Platz in der Matrix, unabhängige Migrationen gehen weiter.
- Die fachliche Logik gehört in Python. Bedienoberflächen lesen den geprüften Zustand und verwenden dieselben abgesicherten Aktionen. Vor einer Schreiboperation werden Identität, aktueller Auftrag und Gerätezustand erneut abgeglichen. Fehler nach dem Versand lösen keine automatische Wiederholung aus.

## Was die Alpha kann

| Bereich | Implementiert | Grenze |
| --- | --- | --- |
| Einrichtung | Slicer mit Token oder E-Mail und Passwort, Kontoabgleich, Neuauswahl und optionale Erneuerung. Web und Android mit eigener Sitzung. | Anwendungsdaten müssen lokal vorliegen. Web und Android sind nur mit Testdaten geprüft. Web ist auf Abfragen begrenzt. |
| Cloud und MQTT | Geräte- und Kontoabos, Druckmodus mit 15 Minuten Nachlauf, manueller Schalter und erneutes Verbinden. Cloud-Abruf nach 30 Sekunden während Vorbereitung und Druck, sonst nach 60 Sekunden. Kontrollabruf nach etwa 5 Sekunden bei Auftragswechseln. | Slicer-Cloud und MQTT am internationalen Broker bestätigt. Die Abnahme aller Modelle steht aus. |
| Messwerte | Statussensor und Card mit Temperaturen, Fortschritt, Laufzeiten und Statistik. Kobra-X-Hardware im Sensor. Beide ACE-Boxen mit getrennter Temperatur, ACE-2-Pro-Feuchte und Trocknungsstatus samt Solltemperatur und Restzeit. | Zwei Boxen und laufende Trocknung simuliert. Physische Abnahme und modellabhängige Sonderfälle offen. |
| Drucküberwachung | Auftragsname, Phase, Zeiten, Schichten, Prognose, Lüfter und Geschwindigkeit in der Card. Einzelentitäten und Binärsensoren für Automationen. Bestätigtes Ergebnis und begrenzter Cloud-Abgleich beim Übergang in den Leerlauf. | Simulation mit MQTT-Ausfall, Projektwechsel und Kobra-X-Berichten. Aktiver Druck und unterschiedliche Firmwarevarianten am Gerät offen. |
| Geräteerkennung | `models.py` löst Herstellerbezeichnungen und bestätigte Modellnummern auf. `capabilities.py` trennt Druckverfahren, gemeldete Funktionen und beobachtetes Zubehör. Die HA-Geräteseite, Card und Diagnose verwenden dieselben Daten. | Zubehör ohne eindeutigen Bericht bleibt unbekannt. Die Freigabe von Steuerungsfunktionen ist gesondert zu prüfen. |
| Filament | Bis zu drei Spulensensoren pro Drucker, gruppierte Card und passive Aktualisierung einzelner Fächer. Die Zuordnung in `spools.py` trennt interne Halterung, externe Einzelspule und ACE. | Kobra X mit und ohne ACE sowie weitere Modelle simuliert. Material und Farbe für editierbare ACE-Fächer simuliert. Auswahl für Druckaufträge und tatsächlicher Verbrauch je Spule offen. |
| Steuerung | Pause, Fortsetzen und Abbrechen als standardmäßig deaktivierte HA-Tasten. ACE-Dialoge mit Bestätigung, vier Vorgaben, Einzug und Abschluss, Rückzug, Nachfüllen und Stopp je Box. Hardwareprofile, Licht und FDM-Druckregler mit Bestätigung und Rückmeldung in der Card. Optionale Abfragen für Licht, Zubehör, Temperatur, Lüfter, Kalibrierung und Extruder nach bestätigtem MQTT-Abonnement. V5-Übersicht, Gerätediagnose, dynamische Hardwareprofile und Druckdetails. Sechs native FDM-, elf ACE- und neun Dateiaktionen mit Geräteauswahl und optionaler Antwort. Lokale Ersatzrollenvorschläge, Warnsensor und Ereignis für Materialmangel. Zusätzliche HA-Steuerelemente für Trocknung, Nachfüllen, Profile und Licht standardmäßig deaktiviert. | Bisher mit simulierten Antworten geprüft. Weitere Befehle und Geräteabnahme offen. |
| Lokaler Druckverlauf | SQLite-Archiv außerhalb des Integrationsordners. Automatischer Import, Auftragsabgleich, lokale Bilder und separater Druckerzähler. | Geräteprüfung von Abschluss, Abbruch, Fehler und Bildwechsel während eines echten Drucks offen. |
| Dashboard | Card mit Editor, Deutsch und Englisch, Modellansicht, animierte 3D-Druckbahnen, Druckbild, Verlauf, HA-Kamera und native Kamerasitzungen | Druckerauswahl am Titel, separate Material- und Diagnosebereiche. Geräteabnahme für Schichtsynchronisation, Agora und Kinesis offen. |

Der Datenweg führt von [Cloud](../custom_components/anyprinthub/cloud.py) und [MQTT](../custom_components/anyprinthub/mqtt.py) über [Telemetrie](../custom_components/anyprinthub/telemetry.py) und [Laufzeit](../custom_components/anyprinthub/runtime.py) zum [gefilterten Zustand](../custom_components/anyprinthub/snapshot.py), [HA-Sensor](../custom_components/anyprinthub/sensor.py) und zur [Card](../custom_components/anyprinthub/anyprinthub-card.js).

## Fortschritt bei Cloud und Diagnose

Die lokale V1-Testfassung diente als Referenz für den einmaligen Sitzungstausch, getrennte Konten, Wartezeiten und bestätigte MQTT-Abonnements. V2 bezieht freigegebene Anwendungsdaten aus einer lokalen Datei oder der HA-Prozessumgebung. Die [Verbindungsdiagnose](../README.md#verbindungsdiagnose) ist in der Card, im Statussensor und als [HA-Diagnoseexport](../custom_components/anyprinthub/diagnostics.py) verfügbar. Tests decken unter anderem zwei Konten, Wartezeiten über einen Reload, abgelaufene Sitzungen, fehlende MQTT-Bestätigung und verspätete Rückmeldungen ab.

## Ergebnis des ersten Live-Tests

Cloud-Anmeldung, Druckerauswahl und eine weitere automatische Cloud-Abfrage funktionierten. Die Diagnose ließ sich über HA abrufen und die ausgelieferte Card-Datei entsprach dem lokalen Stand. MQTT blieb aus. Der erste TLS-Handshake scheiterte bei der Nachprüfung bereits vor der Auswahl der CA. Die genaue Ursache ist offen. Der Test belegt keine allgemeine Verfügbarkeit des Anwendungszugangs.

Der [optionale HTTPS-Download](../custom_components/anyprinthub/ca_package.py) aus der früheren V1-Testfassung ist in V2 separat wählbar. Im lokalen Praxistest lieferte das Linux-Paket von Slicer Next 2.0.0.7 die erwartete öffentliche CA. Nur diese blieb im temporären Testcache. Ein erneuter Abruf verwendete den Cache ohne Netzwerkzugriff. Bei Auswahl von MQTT prüft HA vor dem Speichern zusätzlich die TLS-Verbindung ohne Zugangsdaten. Die Dialoge wurden in einer isolierten HA-Umgebung mit simulierten Antworten geprüft. Der Download wurde bisher nicht auf der laufenden HA-Instanz installiert.

Der [TLS-Vergleich](TLS.md) dokumentiert die Unterschiede zwischen Windows-Slicer, lokaler V1 und V2 sowie die ausstehende Bestätigung durch den Brokerbetreiber.

Beim erneuten Test mit dem internationalen Broker war die erste vom TLS-Client beobachtete Antwort ein Handshake-Fehler. Es gab weder ein ServerHello noch ein Zertifikat zur Prüfung. Auch mit der vorab geprüften öffentlichen CA, mit dem ALPN-Protokollnamen `mqtt`, mit ausschließlich TLS 1.3 und im unabhängigen rustls-Test scheiterte der Aufbau. Aus dem Alarm allein lässt sich der Ablehnungsgrund nicht ableiten. Im lokalen Test mit einem verifizierbaren Broker funktionierten CA-Abruf, Hostnamenprüfung, Abonnements und Empfang. Die V2-Anzeige unterscheidet jetzt TLS-Ablehnung, Zertifikatsfehler und Nichterreichbarkeit. V2 akzeptiert inzwischen [nur für MQTT SHA-1-Signaturen](TLS.md#sha-1-ausnahme-für-mqtt). Im anschließenden Praxistest gelangen die TLS-Verbindung, die MQTT-Anmeldung, die Bestätigung der angeforderten Abonnements und der Empfang verwertbarer Berichte. Die passive Diagnose trennt je Drucker den Empfang von der Auswertung und zählt feste Nachrichtentypen.

## Dateien und Druckvorbereitung

Die Card lädt Konto, Dateien und Vorschauen bei Bedarf. Ordnerbefehle erfordern eine Bestätigung, Druckstarts eine separate, einmalige Freigabe mit erneuter Zustandsprüfung. Browser-, Transport- und HA-Tests verwenden simulierte Antworten. Lokale G-Code-Prüfung, Cloud- und Direktupload, Abbruch, Einzeldateilöschung und Materialkosten sind implementiert. Die Geräteabnahme je Modell, reale Schreibvorgänge beim Anbieter, automatische Entfernung temporärer Dateien und V1-Automationsschnittstellen bleiben offen.

## Lokale Spulenverwaltung

Der Kobra X erhält eine gemeinsame Ansicht für interne und ACE-Spulen, Profilvorschau und lokale Bestandsdaten. Die Druckvorprüfung kombiniert Materialfamilien, Farbvorschläge, Düsendurchmesser, Plattentyp und Vorrat. Echte Profiländerungen und Drucke mit abweichenden Varianten sind separat abzunehmen.

Stabile Rollen-IDs, manuelle Zuordnung, Korrekturen und Kosten werden pro Konto in SQLite gespeichert. Tages- und Monatsgrenzen verwenden HA-Ortszeit. Verbrauch nur für beobachtete, eindeutig zugeordnete Abschlüsse buchen. Reale Chip-Erkennung und Verbrauch über einen vollständigen Druck bleiben Abnahmeaufgaben.

## Druckassistent

Ergänzt sind Restzeit mit Quellenangabe, eine optionale Warteschlange und getrennt freizugebende Schalter für Schutz, KI und Spülmenge. Reale Schreibtests, Detailabnahme während eines Drucks und weitere Modellvarianten bleiben offen. Kalibrierung und Filamentwechsel sind davon unabhängig.

Die Geräteansicht trennt aktive Überwachung und echte Störungen. Firmwarefortschritt, Trocknungsvorschläge, lokales Abschlussfoto und Diagnoseexport sind Teil der Card. Für die irreversible Objektwahl gelten eine kurzlebige Auswahl, erneute Geräteprüfung und ausdrückliche Bestätigung. Siehe [Abnahmegrenzen](MIGRATION.md#druckassistent-und-objektwahl).

## Verbindliche Prioritäten

1. **Live-Zugang und öffentliche Bereitstellung getrennt klären.** Der lokale Offline-Test mit externen Anwendungsdaten prüft die Signaturbildung und die Sitzungsübernahme. Die Antworten sind simuliert. Weitere Live-Tests vorzugsweise mit separatem Testkonto durchführen. Die [Einrichtung](../README.md#einrichtung) beschreibt die lokale Datei. In einer getrennten Testinstanz zuerst Cloud allein prüfen, dann mit Zustimmung CA und MQTT. Bei abgelehnter Zertifikatskette bleibt die Cloud nutzbar. Die öffentliche Verteilung von Anwendungsdaten ist ungeklärt. Das Installationspaket enthält keine Anwendungsdaten, Client-Schlüssel oder alte CA.
2. **Diagnose in der Testinstanz abnehmen.** Anzeigen mit tatsächlichen Abfragen, Broker-Bestätigungen und dem Verhalten bei Verbindungsverlust vergleichen. Den vollständigen HA-Download einschließlich der von HA ergänzten Systemangaben vor jeder Weitergabe prüfen.
3. **Fähigkeiten pro Drucker erfassen.** Boxen, Spulen, Feuchte, Trocknung, Bauraum, Platte, Düse und Statistik aus bestätigten Feldern ableiten. Unbekannte Werte offenlassen. Bei Firmwareänderungen neue Felder zunächst mit synthetischen Beispielen prüfen. Fehlende Werte und echte Nullwerte unterscheiden.
4. **Steuerung schrittweise ergänzen.** Erst bestätigte Befehle freigeben. Bei Druckstart aus Cloud, lokalem Speicher oder USB müssen Auftrag, Drucker und Material nach einem Druckerwechsel zusammenpassen. ACE-Zuordnung, Nachfüllen, Trocknung sowie Platten- und Düsenwechsel gesondert testen.
5. **Panel und Kamera abnehmen.** Gemeinsame Datenbasis für Card und Seitenleiste verwenden. Nur unterstützte Bedienelemente anbieten. Lokale Kamera, Kinesis und Agora getrennt behandeln und erst beim Öffnen initialisieren.
6. **Ablösung prüfen.** Frische Installation, Neustart, erneute Anmeldung, mehrere Drucker, Offline-Betrieb und Entfernen der Integration in isoliertem HA testen. Entitäten und Automationen je Konto zuordnen, fehlende Funktionen ausweisen und den Rückweg prüfen. Eine Freigabe zur vollständigen Ablösung setzt die Abnahme aller Matrixpunkte voraus.

## V1 als fachliche Referenz

Vergleichsstände in [hass-anycubic_cloud_v3](https://github.com/ljschmitt/hass-anycubic_cloud_v3) sind `master` bei `e8a3b50d` (0.5.6) und `beta` bei `1babb24e` (0.5.7-beta.6). Die folgenden Dateinamen beziehen sich auf dessen Verzeichnis `tests/` im Beta-Stand. Verwende die Fälle als Vorlage für eigene V2-Tests mit synthetischen Daten. Keine Laufzeitabhängigkeit von V1 einbauen.

| Prüffall | Referenztests |
| --- | --- |
| Keine doppelte Anmeldung, Fehler und Wartezeiten | `test_config_flow_auth_retry.py`, `test_cloud_transport.py`, `test_setup_error_handling.py` |
| Nivellierung bleibt aktiv, verspätete Meldungen starten keinen beendeten Auftrag neu | `test_mqtt_firmware_reports.py`, `test_printer_display_frontend.cjs` |
| Druckzeit und Einheiten, unbekannte Werte | `test_print_time_units.py`, `test_print_time_frontend.cjs` |
| Kobra X ohne ACE sendet für Spulen 1–4 die Druckindizes 0–3. Mit ACE bleibt der reservierte Zugang gesperrt. | `test_print_slot_mapping.py`, `test_rack_printing.py`, `test_external_shelves.py` |
| Trocknung, Hardware und Druckoptionen | `test_ace_drying.py`, `test_build_plate_selection.py`, `test_start_options.py` |
| Kamerastart und Aufräumen | `test_camera_session.py`, `test_camera_lazy_frontend.cjs`, `test_kinesis_viewer_frontend.cjs` |
| Diagnose ohne private Daten | `test_printer_diagnostics.py` |

Für V2 gelten die [Testanleitung](../README.md#tests) und der [Workflow](../.github/workflows/checks.yml). Die Tests simulieren Cloud-Antworten und verwenden für TLS einen lokalen Broker. Ein erfolgreicher Durchlauf bestätigt keine Live-Kompatibilität mit einem bestimmten Druckermodell.
