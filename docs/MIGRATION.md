# Migrationsmatrix V1 → AnyPrintHub

Vollständige Ablösung ist das Abnahmekriterium. Referenzen sind [V1 Beta 5](https://github.com/ljschmitt/hass-anycubic_cloud_v3/tree/379d259414c3238e75cfabbc21346e3be6853c24), die lokale Testfassung mit zusätzlichen Sitzungs- und TLS-Tests sowie die dortige README. Das Inventar umfasst alle 88 Entitätsschlüssel der acht V1-Plattformen, 34 registrierte Dienste, beide WebSocket-Kommandos, Einrichtung, Hintergrundfunktionen, Modelle und die Oberfläche. V1 wird weder importiert noch zur Laufzeit abgefragt.

**Status** · Geprüft = automatisierter Nachweis für den genannten Teil. Teilweise = Funktion oder Abnahme fehlt. Offen = noch umzusetzen. Blockiert = konkret benannte externe Voraussetzung. Ein Sensorattribut ersetzt für bestehende Automationen noch keine eigenständige Entität. Für jede Zeile bleibt die physische Abnahme offen, soweit sie nicht ausdrücklich belegt ist.

## P0 · Verbindungen und Lebenszyklus

| V1-Funktion | Stand in V2 | Prüfung und noch erforderlicher Nachweis |
|---|---|---|
| Eigenständige Einrichtung, mehrere Konten, Druckerliste, Auswahl, Neuauswahl | Geprüft · `config_flow.py` | `test_ha.py`, falsches Konto abweisen, Auswahl erhalten. Frühere Live-Abfrage mit zwei Druckern erfolgreich. |
| Slicer-Token und Anmeldung mit E-Mail, Passwort, Autorisierungscode und PKCE | Geprüft · `password_login.py`, `cloud.py` | `test_password_login.py` und `test_transport.py`. Bei Browserpflicht, MFA oder CAPTCHA interaktive Herstelleranmeldung. |
| Web- und Android-Profil, Gerätekennung | Teilweise · eigene Sitzung, Gerätekennung für Android, nur Abfragen für Web | `test_ha.py`, `test_transport.py` und `test_ca_store.py` prüfen Profiltrennung und Android-Anmeldeformat. Herstellerzugang und Rechte live bestätigen. |
| Token-Bereitstellung für Windows, macOS und Linux | Teilweise · direkte Eingabe und Passwortdialog | V1-Hilfen zur Tokenbeschaffung und Plattformtests fachlich prüfen. Bevorzugt autorisierter OAuth-Rücksprung mit PKCE. Keine Suche in fremden Logs oder Prozessspeichern. |
| Anfrageauthentifizierung, Anwendungsschlüssel, HTTPS, Zeitlimits und Antwortgrenzen | Geprüft · `Application`, `Cloud` | Externe Konfiguration und bereinigtes ZIP geprüft. Für die allgemeine Bereitstellung fehlt die Bestätigung eigener Anwendungsdaten. |
| Neustart, Handover, erneute Anmeldung, Sitzung nach Ablehnung ersetzen | Teilweise · Sitzungswiederverwendung und optionaler Access-Token | `test_ha.py` prüft Einmalaustausch, Konto, Konkurrenz und MQTT-Wechsel. Abgelaufener Access-Token benötigt erneute Anmeldung. Live-Erneuerung offen. |
| HTTP 401, 429, 503, JSON-Wartezeit, Kontotrennung, Neustart nach Fehler | Geprüft · `cloud.py`, `runtime.py` | Sperre über Reload, keine Passwortwiederholung, keine MQTT-bedingte Neuanmeldung. Neustart beendet die Sperre im Arbeitsspeicher. |
| CA nach Einwilligung laden, Cache und Abbruch | Geprüft · `ca_store.py`, `ca_package.py` | HTTPS-Paket real geprüft. Direkter Abruf am Testbroker geprüft. Falsche CA und falschen Hostnamen ablehnen. |
| TLS, MQTT 3.1.1, Anmeldung ohne Clientdateien | Geprüft · SHA-1-Ausnahme nur für MQTT | [TLS-Vergleich](TLS.md). Anmeldung, bestätigte Abos und Berichte am internationalen Broker beobachtet. Die SHA-1-Ausnahme bleibt ein Risiko. |
| Berichte je Drucker, erneute Anmeldung nach Trennung, SUBACK und Timeout | Teilweise · `mqtt.py`, `connection.py`, `telemetry.py` | Lokaler TLS-Broker, beide Topic-Muster, ungültige Nachrichten und verspätete Callbacks in `test_ca_store.py` und `test_transport.py`. `status/workReport` mit `free` im Live-Test für zwei Modelle in Sensor und Diagnose bestätigt. Quittungen zählen nur als Empfang. `busy` bisher simuliert. Weitere Modelle und Wiederanmeldung nach Verbindungsabbruch offen. |
| Kontoabos für Slice- und FDM-Slice-Berichte | Teilweise · geprüfte Kontokennung, vollständige Quittungen und Empfangszeit | Lokaler TLS-Broker bestätigt beide Abos. Zuordnung zum Slicing-Auftrag und Statusverarbeitung offen. |
| MQTT aus, dauerhaft, nur bei Druck, Leerlauf, manuell verbinden, Aktualisierung | Geprüft · drei Betriebsarten, Cloud-Rückfall und Reconnect | `test_ha.py` prüft Druckerauswahl, 15 Minuten Nachlauf, manuelles Halten und fünf Minuten Sperre nach Aktualisierung. |
| Automatische Statusabfragen | Teilweise · gemeinsame Druckerliste je Konto, 60 Sekunden bei Pause, Leerlauf oder offline, 30 Sekunden während Vorbereitung und Druck. Kontrollabruf nach 5 Sekunden bei Start, Ende oder Wechsel des Betriebszustands. | `test_ha.py` simuliert zwei Geräte, gleichzeitigen MQTT-Empfang, Auftragswechsel und Server-Wartezeit. Im Praxistest bestätigten sich der minütliche Listenabruf und die MQTT-Leerlaufmeldung. Reale Druckphasen und weitere Modelle offen. Die Lichtabfrage ist optional und simuliert geprüft. Weitere aktive V1-Geräteabfragen bleiben offen. |
| Änderungen an Geräteschlüsseln und Sitzung, Abmeldung, Entladen, Shutdown | Teilweise · generationengebundene Worker und eigener Geräteeintrag je Drucker | `test_ha.py` prüft HA-Stopp vor und nach Entladen, einmaliges Beenden des MQTT-Workers, Timer, HTTP-Sitzung und Listener-Abmeldung. V1 trennt den einmaligen Stopp vom Entladen. In V2 entfernt die gemeinsame Aufräumroutine den regulären Listener genau einmal. HA Core 2026.12.4 beendete sich im Praxistest ohne Listener-Fehler und meldete nach dem Neustart bestätigte Abonnements für beide Drucker. Panel und Registry-Bereinigung ausstehend. |
| Einrichtungsfehler, Status, Diagnoseexport und private Ereignisse | Teilweise · `diagnostics.py` | Empfang und Auswertung je Drucker mit festen Kategorien und Zählern ohne Rohdaten. `test_ha.py` und `card_browser.py` prüfen Trennung, Datenschutz, Offline-Anzeige und DE/EN. V1-Druckeraufnahme und rotierende Protokolle offen. |

## P1 · Geräte, Befehle und Daten

Alle V1-Schlüssel sind unten einzeln nachschlagbar. `Teilweise` bei Messwerten bezeichnet die Abbildung im Statussensor oder MQTT-Empfang. Für Parität sind stabile Einzelentitäten, Einheiten, Verfügbarkeit, Gerätezuordnung und Migration erforderlich.

| V1-Plattform | Schlüssel | Stand und V2-Ziel |
|---|---|---|
| binary_sensor | `printer_online`, `mqtt_connection_active` | Teilweise · Separate Binärsensoren für Drucker und bestätigte MQTT-Abos pro Gerät. |
| binary_sensor | `job_in_progress`, `job_complete`, `job_failed`, `job_is_paused`, `is_busy`, `is_available` | Teilweise · Binärsensoren plus job_cancelled, job_phase und last_job_result. Abbruch und expliziter Fehler getrennt. Bis zu drei Abgleiche für dieselbe Projekt-ID im Leerlauf. |
| binary_sensor | `dry_status_is_drying`, `secondary_dry_status_is_drying` | Teilweise · Binärsensor je gemeldeter Box. Aktive Trocknung und zweite Box simuliert. |
| sensor | `current_status`, `print_count`, `total_print_time`, `total_material_used` | Teilweise · Statussensor plus Einzelwerte für Druckanzahl, Sekunden und Kilogramm. |
| sensor | `build_plate_type`, `nozzle_diameter`, `nozzle_material` | Teilweise · Attribut und optionale Einzelentitäten beim ersten Messwert. Standardmäßig deaktiviert. |
| sensor | `curr_nozzle_temp`, `curr_hotbed_temp`, `target_nozzle_temp`, `target_hotbed_temp` | Teilweise · Einzelentitäten für Ist- und Sollwerte, Card mit Heizsollwerten. |
| sensor | `print_speed_pct`, `fan_speed_pct`, `aux_fan_speed_pct` | Teilweise · Einzelentitäten und Card aus Projektdetails und MQTT-Einstellungen. Zusatzlüfter nach Meldung. |
| sensor | `box_fan_level`, `job_speed_mode` | Teilweise · Stufe und gemeldeter Modus als Sensor und in der Card, Titel aus passender Modusliste. |
| sensor | `job_progress`, `job_state`, `job_time_elapsed`, `job_time_remaining`, `job_current_layer`, `job_total_layers` | Teilweise · Einzelentitäten und Card mit Schicht, Zeit, Phase und Fortschritt. S1-Max-Zeiteinheiten normalisiert. |
| sensor | `job_name`, `job_eta` | Teilweise · Namenssensor mit Dateiname ohne Pfad und Zeitstempelsensor aus Restzeit. Card mit HA-Zeitzone. Kein Prognosewert bei Pause. |
| sensor | `job_z_thick`, `job_model_height`, `job_anti_alias_count`, `job_on_time`, `job_off_time`, `job_bottom_time`, `job_bottom_layers`, `job_z_up_height`, `job_z_up_speed`, `job_z_down_speed` | Teilweise · passive Resin-Sensoren, gefilterte Projekteinstellungen und Card. Sekunden und Millimeter wie in V1, keine angenommene Einheit für Z-Geschwindigkeiten und Schichtdicke. Geräteabnahme offen. |
| sensor | `file_list_local`, `file_list_udisk`, `file_list_cloud` | Teilweise · flüchtige Listen per WebSocket, Pfade und leere Ordner. Separate V1-Sensoren offen |
| sensor | `ace_spools`, `secondary_ace_spools`, `material_rack_spools` | Teilweise · eigene Sensoren und Card mit Farbe, Material, eingezogenem Fach, ACE-2-Pro-Füllstand, externem Halter und reservierter Zuleitung. `spools.py` ordnet per Box-ID und Fachindex zu. Eine einzelne Box in der Detailantwort ergänzt die Druckerliste desselben Abrufs. Zuordnung, Farben, reservierter Zulauf und ausgeblendete Standardfüllstände im Praxistest bestätigt. `test_transport.py`, `test_ha.py` und `card_browser.py` prüfen Kobra X mit 0–2 ACE, Standardmodelle, Cloud/MQTT, Offline und Anzeige. Physischer Spulenwechsel, zweite ACE und Druckstart offen. |
| sensor | `ace_current_temperature`, `ace_humidity`, `secondary_ace_current_temperature`, `secondary_ace_humidity` | Teilweise · Einzelentitäten nach Meldung je Box, Feuchte nur bei ACE 2 Pro. Priorität für MQTT-Messwerte für 120 Sekunden. |
| sensor | `dry_status_target_temperature`, `dry_status_total_duration`, `dry_status_remaining_time`, `secondary_dry_status_target_temperature`, `secondary_dry_status_total_duration`, `secondary_dry_status_remaining_time` | Teilweise · Solltemperatur und Restzeit pro Box als Sensor und in der Card, Kobra-X-Countdown. Gesamtdauer mit firmwareabhängigen Einheiten offen. |
| button | `pause_print`, `resume_print`, `cancel_print` | Teilweise · deaktivierte Tasten, aktuelle Auftrags- und Geräteprüfung, keine automatische Wiederholung. Live-Abnahme nur beaufsichtigt. |
| button | `request_file_list_local`, `request_file_list_udisk`, `request_file_list_cloud` | Teilweise · getrennte Abrufe in der Card. HA-Tasten offen |
| button | `refresh_mqtt_connection` | Geprüft · neue Verbindung mit bestehenden Anmeldedaten, Abrufbegrenzung |
| button | `request_ace_info` | Offen · Abrufbegrenzung und aktuelle Abos prüfen |
| button | `drying_start_preset_1`, `drying_start_preset_2`, `drying_start_preset_3`, `drying_start_preset_4`, `drying_stop` | Teilweise · vier kontoweite Vorgaben, Start und Stopp für Box 0 simuliert |
| button | `secondary_drying_start_preset_1`, `secondary_drying_start_preset_2`, `secondary_drying_start_preset_3`, `secondary_drying_start_preset_4`, `secondary_drying_stop` | Teilweise · separate Tasten und Dialog für Box 1 simuliert |
| image | `job_image_url` | Teilweise · `image.py` liefert die Vorschau des aktiven Auftrags über eine HA-Bildentität. Geräteabnahme mit laufendem Druck offen. |
| light | `camera_light`, `box_light`, `printhead_light` | Teilweise · Statusabfrage 1232 und MQTT-Rückmeldungen am Kobra 3 und Kobra X geprüft. Schaltauftrag 1233 und weitere Geräte offen. |
| select | `nozzle_selection`, `build_plate_selection` | Teilweise · Kobra X mit Leerlaufprüfung, Rücklesen und Schreibsperre simuliert |
| switch | `multi_color_box_runout_refill`, `secondary_multi_color_box_runout_refill` | Teilweise · je Box eigener Schalter und Dialog, Zustandsrückmeldung simuliert |
| switch | `manual_mqtt_connection_enabled` | Geprüft · temporärer Schalter für den Druckmodus |
| update | `fw_version`, `multi_color_box_fw_version`, `secondary_multi_color_box_fw_version` | Offen · Versionen, Update, Fortschritt und Abschluss getrennt für Drucker und beide Boxen |

### V1-Dienste

Die folgenden 34 Dienstnamen sind Migrationsziele. Sechs FDM-Aktionen, elf ACE-Aktionen und neun Dateiaktionen stehen unter der Domain `anyprinthub` bereit. Acht Dienstnamen bleiben offen. V2 nutzt ausschließlich die HA-Geräteauswahl. FDM behält die Wertfelder bei. ACE verlangt Box und lokales Fach auch beim Rückzug und nutzt einen RGB-Farbwähler. Automationen müssen beim Umstieg angepasst werden.

| Bereich | V1-Dienste | Offene Abnahme |
|---|---|---|
| Diagnose | `start_printer_diagnostics`, `export_printer_diagnostics` | Adminrechte, ein Drucker, lokale Aufnahme mit Ablauf und bereinigtem Export |
| Licht | `debug_set_light_status` | Typ und Zustand abgleichen, keine fremden Geräte |
| Slot-Presets | `multi_color_box_set_slot_pla`, `multi_color_box_set_slot_petg`, `multi_color_box_set_slot_abs`, `multi_color_box_set_slot_pacf`, `multi_color_box_set_slot_pc`, `multi_color_box_set_slot_asa`, `multi_color_box_set_slot_hips`, `multi_color_box_set_slot_pa`, `multi_color_box_set_slot_pla_se` | Card und neun native Aktionen mit Farbwahl simuliert. Gerätetest offen. |
| Material | `multi_color_box_filament_extrude`, `multi_color_box_filament_retract` | Einziehen, expliziter Abschluss und Rückzug in der Card und in zwei HA-Aktionen simuliert. Abbruch und Gerätetest offen. |
| Upload | `print_and_upload_save_in_cloud`, `print_and_upload_no_cloud_save` | Card mit lokaler Vorprüfung, Fortschritt, Abbruch, Reservierung, signiertem PUT, Übernahme und Freigabe simuliert. Beide HA-Aktionen mit HA-Dateiauswahl simuliert. Anbieterabnahme und temporäre Löschung offen. |
| Start | `print_file_local`, `print_file_udisk` | Beide HA-Aktionen mit aktuellem Ordner, Geräteprüfung, Spulenzuordnung und Druckoptionen simuliert. Gerätestart offen. |
| Entfernen | `delete_file_local`, `delete_file_udisk`, `delete_file_cloud` | Drei HA-Aktionen mit expliziter Freigabe und erneutem Dateiabgleich simuliert. Echte Quittungen offen. |
| Listen | `request_file_list_local`, `request_file_list_udisk` | HA-Aktionen mit Antwortvariable simuliert. Pfad, Quelle und Auftragskennung je Firmware am Gerät prüfen. |
| Migration | `migrate_entity_ids` | Vorschau, Konflikte, stabile englische IDs und Rückweg |
| FDM | `change_print_speed_mode`, `change_print_target_nozzle_temperature`, `change_print_target_hotbed_temperature`, `change_print_fan_speed`, `change_print_aux_fan_speed`, `change_print_box_fan_speed` | Card und sechs HA-Aktionen verwenden dieselbe Auftragsprüfung. Modi, Temperaturgrenzen, Lüfter, Rechte, Auftragswechsel und Cloud-Fehler in `test_native_fdm_actions` simuliert. Physische Rückmeldung je Modell und Firmware offen. |
| Resin | `change_print_bottom_layers`, `change_print_bottom_time`, `change_print_off_time`, `change_print_on_time` | Modell, Einheit, Eingabegrenzen und Rückmeldung |

## Modelle und Gerätekombinationen

V1-Rückmeldungen sind keine V2-Geräteabnahme. Die allgemeine Erkennung muss auch bei unbekannten Modellen ohne angenommene Steuerungsfunktionen arbeiten. In V2 sind die folgenden Zeilen jeweils teilweise umgesetzt. Offen ist die Geräteabnahme je Variante mit Cloud, TLS, Abos, Berichten, Steuerung und Neustart.

| V1-Modell | Besonderheiten und Akzeptanzfälle |
|---|---|
| Kobra 2 und Kobra 2 Pro | FDM-Basis, Zeitangaben in Minuten, Listen, Steuerung und Fehler ohne ACE |
| Kobra 2 Max (`20023`) | FDM-Basis plus Kinesis-Viewer, Sitzung nur bei Bedarf und vollständiges Aufräumen |
| Kobra 3, Kobra 3 Combo und Combo V2 | Betrieb mit und ohne ACE, Slotwechsel, Druckstart, Kamera, Feuchte nur bei passender Hardware |
| Kobra 3 Max mit ACE 1 Pro | Spulen und Trocknung getrennt nach Box, Kamerasitzung und Trocknungssteuerung gezielt abnehmen |
| Kobra S1 | FDM-Basis und geschlossener Bauraum. Kamera und Kammerlicht bereits in V1 nicht abschließend bestätigt. |
| Kobra S1 Max (`20029`) | Verstrichene Sekunden in Minuten, Restzeit bereits in Minuten. Tests mit Cloud und MQTT. |
| Kobra X (`20030`) | Platte, Düse, Kameralicht, interne Halterung `-1`, ACE 0 und 1, Spulen 1–4 ohne ACE auf Indizes 0–3, mit ACE reservierte Zuleitung, Filamentwechsel und Nivellieren |
| Photon Mono M5s | V1-Basis, Resin-Aufträge und Belichtungsparameter nur nach Gerätebestätigung |
| Anycubic M7 Pro | V1-Basis, Resin-Fähigkeiten getrennt prüfen |
| Weitere Geräte, Firmwarevarianten, externe Halter und ACE 2 Pro | Eigenschaften aus Berichten ableiten. Unbekannte IDs, fehlende optionale Felder, echte Nullwerte und Offline-Zustand getrennt prüfen. |

## Prüfung der Modell- und Fähigkeitserkennung

`test_core.py` prüft alle zwölf Referenzvarianten, Modellnummern, fehlende oder widersprüchliche Angaben, alle 23 Funktionskennungen, Firmwarewechsel sowie Materialplätze und Peripherieberichte. Die drei belegten Modellnummern 20023, 20029 und 20030 stehen in `models.py`. Andere Zuordnungen verwenden Herstellerbezeichnungen. Der technische MQTT-Pfad erfordert die gemeldete Nummer. Unbekannte Kennungen werden gezählt. Weder Funktionskennungen noch Modellnamen erteilen eine Befehlsfreigabe.

`test_transport.py` prüft die Feldauswahl der Resin-Aufträge und die Trennung von Modell und MQTT-Route. `test_ha.py` simuliert zwei unterschiedliche Druckverfahren, Entfernen und Wiederanschließen einer ACE, Firmwarewechsel, Offline-Zustand und Neuladen. `card_browser.py` prüft beide Sprachen, getrennte Klappbereiche und schmale Displays. Die automatische Peripherieabfrage aus V1 würde Druckerbefehle senden und ist kein Teil der passiven Erkennung. Ohne eingehende Meldung bleiben Kamera und USB unbekannt. Die visuelle Prüfung umfasst lokale Druckersymbole, Zubehörzustände, Tastaturbedienung und 320 Pixel Breite.

Im passiven Praxistest nach dem Core-Neustart stimmten Modell, Modellnummer und Firmware für Kobra X und Kobra 3 zwischen Sensor und HA-Geräteeintrag überein. Beide Geräte lieferten MQTT-Berichte und die reguläre Cloud-Aktualisierung funktionierte. Die ausgelieferte Card entsprach dem Paket. Im Browsertest mit den gemeldeten Werten ergaben sich sieben nutzbare Materialplätze bei interner Halterung mit ACE und vier bei einfacher ACE. Bestandsentitäten für fehlende Materialquellen blieben erhalten und waren nicht verfügbar. Die übrigen Modellvarianten, aktive Druckphasen und der Wechsel von Zubehör sind für diese Änderung nur simuliert geprüft.

## Prüfung der visuellen Drucküberwachung

- `image.py` lädt erst bei einem Bildabruf über die HA-Bildentität. Erforderlich sind derselbe Drucker, ein aktiver Auftrag mit passender ID und ein HTTPS-Bild auf einer zugelassenen Herstellerdomain. Keine Weiterleitungen oder Cloud-Anmeldedaten im Bildabruf. PNG, JPEG und WebP werden größenbegrenzt als PNG neu erzeugt. Auftragswechsel und Offline-Zustand verwerfen die Vorschau. Die echte Bildquelle und ihre Verfügbarkeit während eines Drucks bleiben zu bestätigen.
- `anyprinthub/history` prüft das Leserecht für die V2-Statusentität und ordnet Konto und Drucker serverseitig zu. Die Abfrage liefert nur abgeschlossene Aufträge der gewählten Maschine. Keine Rohdaten, Bildadressen oder Projektkennungen im Verlauf. Lokales SQLite-Archiv je Konto und Drucker, zwölf Einträge pro Seite. Über den Listenendpunkt sind Abschluss und Abbruch unterscheidbar. Material ohne Einheit wird nicht umgerechnet. Angaben aus `paint_infos` sind geschätzt.
- Die optionale HA-Kamera bleibt unabhängig. Die Druckerkamera prüft Modell, Konflikte, Zubehör und Videofunktion 7 oder 22. Der Kobra 2 Max unterstützt zusätzlich Kinesis. Bei fehlendem Sitzungsformat bietet V2 den zweiten V1-Versuch erst nach erneutem Klick an. Der Start über Auftrag 1001 erfordert Adminrechte, aktuelle Zuordnung und Bestätigung. Kein automatischer Befehl für Vorschau, Tokenwechsel oder Wiederverbindung. Sitzungsdaten bleiben außerhalb von Entitäten, Verlauf und Diagnose. Agora 4.24.4 stammt direkt aus dem npm-Paket mit dem im V1-Lockfile geprüften Integritätswert. Modul und Lizenz liegen lokal bei.
- `test_transport.py` prüft Zeit- und Materialeinheiten, Seiten und Filter. `test_ha.py` prüft WebSocket-Zuordnung und Bildwechsel. `card_browser.py` prüft die zwölf Modellansichten, den Kamera-Editor, Vergrößern und Schließen, simulierte Livekomponente, Druckbild und Verlauf bei 320 Pixeln. Ein echter Stream ist damit nicht nachgewiesen.

Im passiven Praxistest nach dem Neustart waren die HA-Bildentitäten beiden Druckern zugeordnet und im Leerlauf ohne Bild. Die ausgelieferte Card entsprach dem Paket. Der WebSocket lieferte Aufträge mit Datum, Dauer und teilweise einer Materialschätzung. In einem zweiten Testfall blieb der gefilterte Verlauf auf den ersten beiden Seiten trotz positivem Druckerzähler leer. Die Druckerliste meldete einen separaten Gesamtzähler. Der Zähler der Gerätedetails entsprach dagegen der Anzahl der Einzelaufträge. Die ebenfalls geprüfte V1-Route `printHistory` lieferte dieselben Aufgaben wie `getProjects` ohne zusätzliche ältere Drucke. Der Grund für die serverseitige Abweichung bleibt offen. Das Erscheinungsbild wurde mit anonymisierten Daten im Browser geprüft. Cloud und MQTT lieferten bei beiden Geräten neue Daten. Weder ein Druck noch eine Kamera wurde gestartet.

## Lokaler Verlauf

`archive.py` führt SQLite-Transaktionen im HA-Executor aus. Konto und Drucker grenzen die Daten ab. Projektkennungen und passende MQTT-Aufgaben werden zusammengeführt. Gleichnamige Drucke bleiben getrennt. `history.py` übernimmt abgeschlossene Projekte seitenweise nach dem Start, bei Zustandswechseln und alle 15 Minuten. Aktive Aufträge werden zwischengespeichert und erst bei bestätigtem Ergebnis angezeigt. Eine leere Cloud-Antwort löscht keine Daten. Der Druckerzähler stammt weiter aus der Druckerliste. Die Projektroute bietet bei den gleichen Aufgaben mehr Details als `printHistory`.

`image.py` lässt zusätzlich drei konkret geprüfte HTTPS-Speicherorte der Projektbilder zu. Der Import verkleinert die Bilder auf höchstens 144 Pixel pro Seite und speichert sie ohne externe Adresse. Bei fehlendem Bild bleibt der Auftrag sichtbar. Die Tests prüfen getrennte Drucker und Konten, Nachladen, doppelte Meldungen, Änderungen der Projektdaten, Neuladen mit gespeicherten Bildern, Cloud-Ausfall und die mobile Leeranzeige. Ein echter Druck und die Wiederherstellung einer vollständigen HA-Sicherung sind gesondert abzunehmen.

Nach dem freigegebenen Core-Neustart wurden alle verfügbaren Einzelaufträge und die verknüpften Vorschaubilder lokal übernommen. Die Datenbankprüfung meldete keine Fehler. Die Zahl eindeutiger Aufträge entsprach der Summe über alle WebSocket-Seiten. Die Metadaten enthielten keine signierten Adressen oder Dateipfade. Bei positivem Druckerzähler und leerer Cloud-Liste blieb das Archiv leer. Die Card wurde bei 320 Pixeln mit anonymisierten Daten geprüft. Für beide Drucker trafen anschließend Cloud-Daten und MQTT-Berichte ein. Die Wiederverwendung einer bereits gefüllten Datenbank nach Neuladen wurde in der isolierten HA-Testumgebung geprüft.

## Prüfung der Drucküberwachung

Die neuen Einzelentitäten und die Zuordnung zum Drucker prüft `test_ha.py` mit zwei simulierten Druckern, später erkannten ACE-Werten, Pause, Abschluss ohne MQTT, veralteter Task-ID, Fehler, Abbruch und Offline-Zustand. `test_transport.py` prüft das Lesen der Projektdetails, eingebettete Einstellungen und Namen. `card_browser.py` prüft den Wechsel zwischen Druck und Leerlauf bei 320 Pixeln. Beim passiven Praxistest nach dem HA-Neustart waren beide Drucker online. Der regelmäßige Cloud-Abruf und verarbeitete MQTT-Berichte waren je Gerät nachweisbar. Die aktivierten Namenssensoren meldeten im Leerlauf keinen Auftrag. Die gefilterten Live-Werte stimmten mit den Einzelentitäten und der kompakten Card im Browser überein. Ein laufender Druck, die Prognose und der tatsächliche Druckabschluss sowie weitere Firmwarevarianten und die Migration bestehender Automationen bleiben offen.

### Native Dateiaktionen

Nach dem Neustart lieferte HA alle 26 Aktionen mit Symbolen, Eingabefeldern und deutschen und englischen Texten. Beide Drucker waren online und lieferten frische MQTT-Berichte. Die Cloud-Dateiliste wurde lesend abgerufen. Keine Druckerbefehle, Uploads oder Löschungen am echten System.

`test_native_file_actions` prüft alle neun Dienstnamen über die HA-Registrierung mit simulierten Cloud- und MQTT-Antworten. Die Tests decken Rechte, Freigabe, abweichende Listen, falsche Ziele, ungültige Dateien, einmalig nutzbare Uploads sowie permanente und temporäre Ablage ab. Für Start und Löschen auf Drucker oder USB verlangt V2 zuordenbare Ordnerantworten mit Auftragskennung. Ohne diese Bestätigung bleibt die Bedienung am Drucker. Automationen mit gespeicherter Freigabe benötigen keine weitere Interaktion. Die reale Geräteabnahme bleibt offen.

### Slicer-Workbench und Statusabfragen

- Die V5-Übersicht ergänzt die bisherigen Endpunkte nur bei übereinstimmender Drucker-ID, Modellnummer und Geräteschlüssel. Die Hardwareauswahl verwendet die Schnittmenge aus den Antworten von `/v5/printer/settings/options` und den geprüften V2-Profilen. Unbekannte Kombinationen werden nicht angeboten.
- Die fünf optionalen Statusabfragen verwenden ausschließlich Zubehör (1231), Temperatur (1222), Lüfter (1241), Kalibrierung (1260 mit leerem Datenobjekt) und Extruder (1262). V2 prüft vor jeder einzelnen Abfrage Zustimmung, Gerätezustand, Route, Cloud und bestätigte MQTT-Abonnements. Kamera, Kalibrierung und Extruder werden dadurch nicht gestartet. Eine Annahme durch die Cloud gilt nicht als Zustandsmeldung.
- Die Card stellt die letzten Videomeldungen und den Anschlussstatus getrennt dar. Meldungen zu Kalibrierung und Extruder sind zeitlich begrenzt. Gerätefehler aus V5 werden über den sprachabhängigen Herstellerkatalog aufgelöst. Nur HTTPS-Hilfe auf festgelegten Anycubic-Domains ist verlinkt.
- Der Hintergrundimport ergänzt vorhandene Projekte aus `/v5/project/printHistory/detail` einzeln im Leerlauf. Die Datenbank speichert ausgewählte Zahlenwerte innerhalb vorhandener Einträge. Sie verwendet keine zusätzlichen Klartext-IDs. Kein Import aus Gesamtzählern.
- Tests in `test_transport.py`, `test_ha.py` und `card_browser.py` prüfen HTTP-Formate, MQTT, Freigaben, Zustandswechsel, Archiv und Ansicht. Die Fehleranzeige und der Wechsel zum aktiven Abfrageintervall wurden simuliert.
- Im Leerlauf auf Kobra X und Kobra 3 geprüft: Beide lieferten V5-Gerätedaten, Düsen- und Plattenprofile sowie auswertbare MQTT-Berichte für Zubehör (Kamera und USB), Temperatur, Lüfter und Licht. Der Kobra X lieferte zusätzlich Kalibrierungs- und Extruderstatus. Auf dem Kobra 3 blieben diese beiden Abfragen mangels passender Modellmerkmale aus. Die Hardwareprofile wurden dort nur angezeigt.
- Die Verlaufsansicht zeigte ergänzte Slicer-Daten für vorhandene Kobra-X-Aufträge. Beim Kobra 3 lieferte der Gesamtzähler keine zuordenbaren Projekte. Die Darstellung wurde isoliert mit gefilterten Gerätedaten geprüft. Echte Druckphasen, Fehlerzustände, Kamerastreams, Steuervorgänge und weitere Modelle sind für diese Erweiterung noch offen.

### Kamerastart bei gleichzeitiger Cloud-Abfrage

Die Card lädt das Videomodul für reine Agora-Geräte vor dem Öffnungsauftrag. Nur die ausdrückliche HA-Antwort `camera_busy` vor dem Versand erlaubt bis zu fünf Sekunden Wartezeit. Für das erste Bild gelten 30 Sekunden wie im Slicer. `card_browser.py` simuliert den ersten Start beim Kobra 3 über HTTP, den Wechsel zum Kobra X und zurück, fehlendes WebRTC, andere Zuschauer, Abbruch und einen fehlgeschlagenen Auftrag ohne Wiederholung. Eine echte Kamerasitzung und die Ursache des gemeldeten ersten Aussetzers bleiben offen.

### Hardware und Druckregler

V2 übernimmt die V1-Zuordnung für den Kobra X. Die acht Düsenprofile kombinieren gehärteten Stahl oder Messing mit den jeweils unterstützten Durchmessern. Drei Druckplatten stehen zur Wahl. Vor Auftrag 1253 prüft V2 Geräteidentität, aktuelle Auswahl, Leerlauf und Kanalzahl über die Cloud-Eigenschaften. Die Rückmeldung erfordert ein erneutes Auslesen. Die frühere Zuordnung von Typ 1 zum Kameralicht außerhalb des Kobra X war fehlerhaft.

Die lokale Slicer-Workbench (`centralPrinterInit`, `http_light` und MQTT-Verarbeitung in `topic_v3`) wartet auf das MQTT-Abonnement. V2 nutzt die dortige HTTP-Variante mit `order_id` 1232 und `printer_id` ohne Projekt. Wie in V1 kommt der Zustand über MQTT. Diese Abfrage ist standardmäßig aus und getrennt vom Schaltauftrag 1233. Bei erneuter Verbindung gilt ein Mindestabstand von 60 Sekunden je Gerät. Vollständige Listen in `data.lights` ersetzen den Bestand. Einzelmeldungen ändern nur den gemeldeten Typ. Typ 1 bezeichnet das Druckkopflicht, 2 das Gehäuselicht und 3 das Kameralicht. Nach drei Minuten bleibt der letzte Wert mit Zeitangabe in der Card, bis MQTT oder der Drucker offline geht. Die HA-Entität verwendet nur aktuelle Werte. `test_transport.py` und `test_ha.py` simulieren die Abfrage, fehlerhafte Listen, Einwilligung, Verbindungswechsel und getrennte Zustände. Beim HA-Test nach Aktivierung der Option verarbeitete V2 pro Drucker genau eine Lichtmeldung. Der Kobra 3 meldete Typ 1 und 3 mit unterschiedlichen Zuständen, der Kobra X nur Typ 3. Die isolierte Card zeigte mit gefilterten HA-Daten die passenden drei Zustände und nach drei Minuten jeweils den letzten Wert mit Uhrzeit. Beide Geräte lieferten weiter reguläre MQTT-Berichte ohne erneute Lichtabfrage. Nur die Lichtabfrage war freigegeben. Das Schalten der Lampen und der Kamerastart bleiben am Gerät ungeprüft.

Druckauftrag 6 überträgt genau einen Wert für das aktuell druckende FDM-Projekt. Die Temperaturgrenzen stammen aus `temp.limit`. Als zusätzliche Eingabegrenze verwirft V2 unplausible Bereiche oberhalb von 350 °C für die Düse und 150 °C für das Bett. Das sind keine Temperaturempfehlungen. Die Modi stammen aus `print_speed_model_des`. Lüfter benötigen einen gemeldeten Wert und folgen dem V1-Bereich 0 bis 100. Die Interpretation der Gehäuselüfterstufe ist noch pro Modell zu prüfen. Ein Auftrag wird bei fehlender Bestätigung nicht erneut gesendet.

`test_transport.py` prüft Formate, Grenzwerte und Rückmeldungen. `test_ha.py` prüft konkurrierende Zustände, Rechte, Profile, die Bindung an den Auftrag und die Rückmeldung. `card_browser.py` prüft die Dialoge und Sperren auf schmalen Bildschirmen. Beaufsichtigte Geräteversuche bleiben offen.

Beim früheren passiven HA-Test vor Einführung der Lichtabfrage waren beide Drucker im Leerlauf. Beim Kobra X waren die beiden Profilwähler und das Kameralicht vorhanden, beim Kobra 3 nur das Kameralicht. Alle vier zusätzlichen HA-Entitäten waren standardmäßig deaktiviert. Ohne Lichtmeldung blieb der Zustand unbekannt. HA lieferte die Card und die lokal gebündelte WebP-Grafik unverändert aus. Eine isolierte Browseransicht mit gefilterten HA-Werten prüfte die Bildzuordnung und Dialoge bei 320 Pixeln. Beide Geräte lieferten verwertbare MQTT-Berichte. Es wurden keine Druckerbefehle gesendet.

### ACE-Steuerung

Nach dem Neustart lieferte HA die 17 Aktionen mit korrekten Auswahlelementen, Symbolen und Übersetzungen in beiden Sprachen. Kobra X und Kobra 3 meldeten je eine ACE und frische MQTT-Berichte. Mit gefilterten Daten zeigte der isolierte Browser je vier interaktive ACE-Fächer und den Weg zur lokalen Zuordnung. Ohne verwaltete Rollen blieb der Warnsensor erwartungsgemäß unbekannt. Materialwechsel, Benachrichtigungsauslöser mit echten Gewichten und physische Gerätewirkung sind noch offen. Keine Druckerbefehle gesendet.

`test_native_ace_actions` prüft alle elf Aktionen mit HA-Berechtigungen, Geräten, lokaler Fachnummer und simulierten Rückmeldungen. `test_transport.py` prüft Ersatzrollen nach Material, Farbe, Bestand und Belegung. `test_ha.py` prüft den Problemsensor `filament_low` und das Ereignis `anyprinthub_material_shortage` ohne Rollen- oder Dateinamen. `card_browser.py` prüft die Übergabe zur Spulenverwaltung sowie eine geänderte Auswahl vor erneuter Druckprüfung. Vorschläge verwenden lokale Bestände. Ein physischer Wechsel ist damit nicht belegt.

`ace.py` beschreibt die erlaubten Felder der V1-Aufträge 1207, 1208, 1211 und 1212. Boxen 0 und 1 werden einzeln adressiert. Für Material und Einzug zählt ausschließlich das lokale Fach 1–4, auf der Leitung 0–3. Rückzug verwendet wie V1 den Index −1 und erfordert darum einen eindeutigen Filamentweg. Der Kobra-X-Halter −1 ist keine ACE. Unbekannte, leere oder automatisch erkannte Fächer erhalten keinen Materialeditor. Die Aktualisierung verwendet ausschließlich reguläre Cloud-Abfragen und eingehende MQTT-Berichte.

`test_transport.py` prüft die sieben Varianten, Eingabegrenzen und MQTT-Rückmeldungen. `test_ha.py` simuliert zwei Boxen, eine unvollständige Detailantwort, geänderte Auswahl, gesperrte Aktionen und konkurrierende Zugriffe. `card_browser.py` prüft die Vorschau, Bestätigung und Abbruch am schmalen Bildschirm. Eine Auftrags-ID belegt nur den Cloud-Eingang. Der Abschluss des Einzugs hat keine eindeutige Rückmeldung. Für die Abnahme fehlen beaufsichtigte Versuche an ACE 1 Pro, ACE 2 Pro und Doppel-ACE, insbesondere Einzug und Abschluss, physische Wirkung und unabhängiger Trocknungsstopp. Bis dahin am Drucker prüfen und bei Unklarheit dort bedienen.

Nach dem HA-Neustart wurden Kobra X und Kobra 3 passiv geprüft. Beide meldeten je vier belegte ACE-Fächer, unterschiedliche Nachfüllzustände und inaktive Trocknung. Je Box wurden sechs deaktivierte Steuerelemente registriert. Die ausgelieferte Card entsprach dem Paket. Im isolierten Browser stimmten die Dialoge und Schalter bei 320 Pixeln mit den gefilterten HA-Werten überein. Cloud-Aktualisierung, bestätigte Abonnements und verarbeitete MQTT-Berichte waren für beide Drucker nachweisbar. Keine Druckerbefehle gesendet.

## Querschnitt und Bedienung

| Bereich | Status und Ziel |
|---|---|
| Cloud-Projekte | Teilweise · aktuellste gelistete Aufträge aktiver Geräte, Status und Zeiten. GET auf Projektdetails für Tempo und Lüfter. Der Import liest die Projektseiten automatisch und behält ältere lokale Einträge. G-Code- und Speicherinformationen bei Bedarf. Monitor offen. |
| Spulenbestand | V2-Erweiterung · lokale Rollen-ID, Slotwechsel, Korrektur, Schwelle, Kosten, Tages-, Monats- und Gesamtbilanz. SKU ist keine Rollen-ID. Keine belastbare Chip-ID in den passiv geprüften Slotdaten. Chipwechsel und Mehrfachmeldungen simuliert. Aktiver Druck und reale Chip-Erkennung offen. |
| Druckstart | Teilweise · Cloud, lokal und USB mit fünf modellabhängigen Optionen, Spulenzuordnung und einmaliger Freigabe. Auftrag, Sperren, leere Ordner und Kobra-X-Indizes simuliert. Upload und Direktdruck simuliert. Material und Rollenpreise je Slot geprüft. Reale Geräteabnahme, Resin und Ereignis `print_cloud_start` offen. |
| Kamera und WebSockets | Teilweise · HA-Kamera, native Agora- und Kinesis-Sitzung, Vollbild und manueller Neustart. Echte Kameras, Firmwarevarianten, lange Sitzungen und Tokenablauf an Geräten offen. Der echte Start erfordert einen Druckerbefehl. |
| Geräteverwaltung | Teilweise · pro Konto getrennte HA-Geräte und erneute Auswahl. Modell, Firmware und dynamische Fähigkeiten aus Cloud und vorhandenen MQTT-Berichten. Umbenennung, Druckerwechsel und Bereinigung nicht mehr gewählter Einträge prüfen. |
| Firmwareberichte | Teilweise · Temperaturen, Lüfter und Auftragsphasen. Einzelne Kalibrierungs- und Filamentschritte werden angezeigt. Detaillierte Kalibrierwerte, OTA, Materialwege, Licht, Eigenschaften und Datei-Quittungen getrennt verarbeiten. Keine erfundenen Zustände bei unbekannten Codes. |
| Optionen | Teilweise · MQTT und Geräteauswahl. Vier Trocknungsvorgaben in der Card. Diagnoseaufnahme, Debug-Optionen und Card-Konfiguration fehlen. |
| Dashboard | Teilweise · eingebaute Card, Editor, Status, Offline-Anzeige, Verbindungsdiagnose, Deutsch und Englisch. Dateimanager und Materialzuordnung in der Card. Gemeinsames HA-Panel mit Mehrdruckerübersicht, Einzelansicht, Spulen, Dateien und Statistik. Separate V1-Nebenansicht noch abgleichen. Die Card bietet bereits Modellvergrößerung, Druckbild, Verlauf und eine vergrößerbare HA-Kameraansicht. |
| Installation und Ablösung | Teilweise · ein Paket, Versionsabgleich und Installation ohne V1. Marketplace-Validierung, Upgrade, Übersetzungen, bestehende Automationen und Dashboard-Zuordnung mit Rückweg testen. Keine Freigabe zur automatischen Änderung von V1. |

### Dashboard in der Seitenleiste

Das Panel begrenzt seine Höhe auf den sichtbaren Bereich, auch wenn Home Assistant dem umgebenden Element keine feste Höhe gibt. `card_browser.py` prüft in dieser Einbettung, dass sich die Druckeransicht mit dem Mausrad über beiden Spalten nach unten und wieder nach oben bewegen lässt.

`panel.js` nutzt die V2-Card für Kamera, Dateien, Spulen und Verlauf. Einträge teilen sich das Panel. Beim Entladen des letzten Kontos wird nur das eigene Panel entfernt. Bei belegtem Pfad `anyprinthub` weicht es auf `anyprinthub-dashboard` aus. Sind beide belegt, bleibt die Card nutzbar. Die lokalen WebP-Abbildungen für Kobra 3 und Kobra X sind KI-Varianten der V1-Produktbilder. Andere Modelle und Ladefehler nutzen die bestehenden Illustrationen.

Die zusätzliche Statistikabfrage liest abgeschlossene Drucke je Drucker, ohne Vorschaubilder und Dateinamen zurückzugeben. Die letzten sechs Monate bis zum neuesten datierten Druck werden in HA-Ortszeit zusammengefasst. Gramm und Kilogramm werden gemeinsam gezählt. Kosten aus Spulenbuchungen sind kontoweit und nur für Admins sichtbar. `test_core.py` prüft Einheiten, Zeitzone, Jahreswechsel und Trennung der Geräte. `test_ha.py` prüft Registrierung, Daten und Berechtigungen. `card_browser.py` prüft Navigation, Vorschau, Dateimanager, Bestand, Diagramme, Berechtigungswechsel und Offline-Anzeige mit 320, 768 und 1200 Pixeln.

Beim passiven HA-Test waren der Seitenleisteneintrag und der Frontend-Pfad erreichbar. Panel, Card und Produktbilder stimmten mit dem Paket überein. Mit gefilterten Daten zweier Geräte liefen alle fünf Ansichten isoliert im Browser, einschließlich eines leeren Verlaufs trotz positivem Druckerzähler. Beide Geräte lieferten nach dem Neustart MQTT-Berichte. In der produktiven Instanz wurden weder Kamera noch Druckeraktionen ausgelöst. Die vollständige Navigation im angemeldeten HA-Frontend und reale Kostenbuchungen bleiben zu prüfen.

### Passive Abnahme der Kameravorschau

Nach dem Neustart waren V2, Cloud und bestätigte MQTT-Abonnements für Kobra X und Kobra 3 verfügbar. Beide lieferten neue Berichte. Beide meldeten die Videofunktion, aber keinen eindeutigen Anschlussstatus der Kamera. HA lieferte Card, Viewer und Agora-Modul mit den geprüften Paket-Hashes. Ein isolierter Browser zeigte mit gefilterten Statusdaten beide Leerlaufansichten ohne Kamerastart. Die lokale Dateianalyse in HA erzeugte für beide Modelle 64 Segmente aus einer synthetischen Datei. Die Zuordnung zu einem laufenden Druck und beide Videotransporte wurden nur simuliert. Ein realer Kameratest benötigt die ausdrückliche Freigabe für den Startbefehl.

### Upload und Dateiverwaltung

Die Card sendet begrenzte Binärblöcke authentifiziert an HA. Sie benötigt Adminrechte und Rechte für die Druckerentität. Der temporäre Dateihandle gehört einer Sitzung. G-Code und signierte URLs bleiben außerhalb von Entitäten und SQLite. Dateiauswahl und Analyse lösen keinen Anbieter-Upload aus. Das Objektziel ist auf HTTPS bei S3 begrenzt. Die Integration folgt keinen Weiterleitungen und sendet dorthin keine Cloud-Anmeldeheader. Bei Übertragungsfehlern versucht sie, die Reservierung freizugeben. Ohne eindeutige Quittung keine automatische Wiederholung.

Die Auswahl unterstützt G-Code und gzip-komprimierten G-Code. Die optionale 3D-Ansicht liest Extrusionsbewegungen aus G-Code, begrenzt auf 32 000 Segmente und 18 Sekunden Analysezeit. Rohdateien werden nicht als Modell archiviert. Nach bestätigtem Direktstart bindet HA die Vorschau innerhalb von fünf Minuten an den ersten passenden Auftrag desselben Druckers mit exakt gleichem Namen und, falls geliefert, passender Datei-ID. Die Auftragskennung trennt Folgedrucke. Bei Fremdstarts oder nach einem HA-Neustart ist eine gleichnamige Datei lokal wählbar. Namensgleichheit beweist keine Inhaltsgleichheit. Makros, Spezialbefehle und vollständige Geometrie sind nicht abgedeckt. Das alternative Druckbild benötigt ein eingebettetes Bild oder Cloud-Vorschaubild. Modellcontainer und Resin-Dateien benötigen eigene Formatprüfungen. Auf Geräten ohne korrelierbare Löschquittung bleibt der Ausgang offen. Prüfe die Liste dort bei Bedarf erneut über die bestätigte Ordnerabfrage. WebSocket-, HTTP-, Transport- und Browser-Tests verwenden synthetische Dateien und simulierte Cloud- und Geräteantworten.

## Tests und Werkzeuge der Referenz

Die Namen bezeichnen V1-Testdateien unter `tests/`. V2 nutzt eigene synthetische Daten und führt die Tests unabhängig von V1 aus. Für offene Tests ist der jeweilige Funktionsblock oben maßgeblich.

| V1-Tests | V2-Nachweis oder weitere Arbeit |
|---|---|
| `test_cloud_transport.py`, `test_config_flow_auth_retry.py`, `test_password_login.py`, `test_setup_error_handling.py` | `test_transport.py`, `test_password_login.py`, `test_ha.py` für Authentifizierung, Sitzungswechsel, Fehler und Wartezeiten |
| `test_ca_store.py`, `test_mqtt_certificate_flow.py`, `test_mqtt_tls.py`, `test_mqtt_reconnect.py` | `test_ca_store.py`, `test_ha.py`, `test_transport.py` für TLS, Paket, Erlaubnis, Wiederverbindung und Quittungen |
| `test_connection_events.py`, `test_connection_trace.py`, `test_printer_diagnostics.py` | `test_ha.py` für Diagnosegrenzen. Ereignisfilter, Rotation und Aufnahme offen. |
| `test_device_registration.py`, `test_entry_lifecycle.py` | `test_ha.py` für Einrichtung, Geräte, Reload und Entladen. Panel-Lebenszyklus bei mehreren Konten und fremdem Pfad geprüft. Gemeinsame FDM- und ACE-Aktionen mit Geräteauswahl, FDM auch nach dem Entladen getestet. |
| `test_slicer_token_commands.py`, `test_slicer_token_recovery.py` | Autorisierte Eingabe und Reauth testen. Keine Übernahme von Zugriffen auf fremde Speicher oder Logs. |
| `test_print_time_units.py`, `test_mqtt_firmware_reports.py` | `test_transport.py` und `test_ha.py` für Zeiten, Leveling und verspätete Meldungen. Vollständige Firmware-Replays offen. |
| `test_ace_drying.py`, `test_loaded_slot.py`, `test_rack_printing.py`, `test_external_shelves.py`, `test_print_slot_mapping.py` | Passive Spulen- und Trocknungsanzeige, lokale und sichtbare Slotnummern, Zuordnungsindizes, Füllstand und Teilberichte getestet. ACE-Aufträge mit simulierten Antworten geprüft. Haltersteuerung und aktive Geräteabnahme offen. |
| `test_build_plate_selection.py`, `test_start_options.py` | Lesewerte teilweise geprüft. Schreibschutz und Bestätigung nach Änderung offen. |
| `test_camera_session.py`, `test_camera_lazy_frontend.cjs`, `test_kinesis_viewer_frontend.cjs` | `test_transport.py`, `test_ha.py` und `card_browser.py` prüfen Modellgrenzen, Endpunkte, Rechte, Video, ICE-Reihenfolge, verspätete Antworten und Aufräumen mit synthetischen Daten. |
| `test_ace_drying_frontend.cjs`, `test_printer_display_frontend.cjs`, `test_print_time_frontend.cjs`, `test_start_options_frontend.cjs` | `card_browser.py` prüft Darstellung, Editor, Zustandswechsel und simulierte Fachdialoge. |

V1 deklariert `file_upload`, `http`, `image` und `panel_custom` als HA-Abhängigkeiten sowie Paho MQTT. Im Frontend nutzt V1 unter anderem Lit, TypeScript, Rollup, Babel, Agora, WebSocket-Helfer, Übersetzungs- und ESLint-Plugins. V1 prüft außerdem mit Hassfest, HACS Action, isort, flake8, mypy und einem Release-Gate. V2 nutzt Paho, HA, Python-Tests und Playwright. Weitere Abhängigkeiten jeweils mit der benötigten Funktion bewerten. In der geprüften V1-Arbeitskopie ist kein projektspezifischer Codex-Skill und kein verpflichtendes Codex-Plugin deklariert.
