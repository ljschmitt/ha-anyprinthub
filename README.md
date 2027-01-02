# AnyPrintHub

**Deine Anycubic-Drucker in Home Assistant**

[English](README.en.md) · [Einrichtung](#einrichtung) · [Dashboard](#dashboard) · [Tests](#tests)

AnyPrintHub soll `hass-anycubic_cloud_v3` vollständig ablösen und alle dort unterstützten Druckermodelle und Steuerungsfunktionen abdecken. Diese Alpha (`2.0.0-alpha.1`) läuft ohne V1. Sie bringt Cloud-Zugang, Sitzungsverwaltung, MQTT über TLS und die Dashboard-Card mit. [Migrationsmatrix](docs/MIGRATION.md) und [Entwicklungsplan](docs/PLAN.md) trennen den aktuellen Funktionsumfang von der ausstehenden Abnahme. Bestehende V1-Einträge und Dashboards werden nicht automatisch verändert.

**Für die Entwicklung in einer getrennten Testinstanz.** Noch kein reguläres Release. Ein freigegebener allgemeiner Anwendungszugang für diese Integration ist offen. Ohne passende Anwendungsdaten endet die Einrichtung vor dem ersten Netzwerkzugriff. Die automatisierten Tests verwenden synthetische Antworten.

## Einrichtung

1. Kopiere `custom_components/anyprinthub` in den entsprechenden Ordner einer separaten Home-Assistant-Testinstanz ab Core 2026.10. Verwende für Tests ein separates Konto. Parallel angemeldete Clients desselben Kontos können einander verdrängen. Lass die produktive Installation unverändert.
2. Stelle nur für diese Anwendung freigegebene Anwendungsdaten bereit. Verwende entweder die lokale JSON-Datei `<config>/.storage/anyprinthub/application.json` oder die Umgebung des HA-Prozesses. Die benötigten Felder stehen unten. Beschränke den Zugriff auf HA und schütze die Sicherungen. Keine Zugangsdaten ins Repository oder in Issues kopieren.
3. Starte die Testinstanz neu. Öffne HA über HTTPS und wähle **Einstellungen → Geräte & Dienste → Integration hinzufügen → AnyPrintHub**. Falls du die frühe V2-Beobachterfassung installiert hast, entferne in der Testinstanz zuerst nur ihren AnyPrintHub-Eintrag.
4. Wähle **slicer** für einen Access-Token oder, falls eingerichtet, E-Mail und Passwort. Browserprüfungen, CAPTCHA und MFA benötigen die offizielle Anmeldung. Für **web** und **android** gib deinen eigenen gültigen Sitzungstoken ein. Bei Android ist zusätzlich die zugehörige Gerätekennung nötig. Beide Profile sind bisher nur lokal mit Testdaten geprüft. Web unterstützt ausschließlich Cloud-Abfragen.
5. Wähle die Drucker aus. Für reine Cloud-Abfragen lass alle MQTT-Optionen leer. Die Auswahl der Drucker lässt sich über **Neu konfigurieren** aus der zuletzt geladenen Druckerliste ändern. Die MQTT-Einstellungen findest du unter **Optionen**.

| Anwendungsdaten | JSON-Feld als Zeichenkette | Umgebungsvariable |
| --- | --- | --- |
| Anwendungskennung | `app_id` | `ANYPRINTHUB_APP_ID` |
| Schlüssel für die Cloud-Signatur | `app_secret` | `ANYPRINTHUB_APP_SECRET` |
| OAuth-Client für die optionale Passwortanmeldung | `client_id` | `ANYPRINTHUB_CLIENT_ID` |

Sobald eine dieser Variablen gesetzt ist, liest HA alle Anwendungsdaten ausschließlich aus der Prozessumgebung. Bei unvollständiger Konfiguration stoppt die Einrichtung vor dem Netzwerkzugriff. Auch mit persönlichem Access-Token sind Anwendungskennung und Signaturschlüssel erforderlich.

HA nutzt beim Neustart den geprüften Sitzungstoken. Optional speichert HA zusätzlich den Access-Token im lokalen Konfigurationseintrag. Damit kann V2 nach Ablehnung der Cloud-Sitzung einmal pro Prüfung eine neue Sitzung anfordern. V2 prüft vor der Übernahme die Kontokennung und verbindet MQTT neu. Bei Netzfehlern oder Wartezeiten bleibt die Sitzung erhalten. Ist auch der Access-Token abgelaufen, ist eine erneute Anmeldung erforderlich. Diese erhält die Druckerauswahl und entfernt den vorher gespeicherten Access-Token, wenn du die Option abwählst. Schütze den Zugriff auf HA und Backups.

Nur **slicer** bietet die automatische Erneuerung. HA speichert Sitzung, Konto- und Druckerkennungen, MQTT-Auswahl und gegebenenfalls die Android-Gerätekennung lokal. Das Passwort wird verworfen. Bei der erneuten Anmeldung bleibt das Profil erhalten.

### MQTT und Zertifikate

Bei der Einrichtung und in den Optionen kannst du den CA-Abruf und MQTT getrennt auswählen. HA verwendet eine vorhandene CA nur bei passendem SHA-256-Fingerabdruck.

| Auswahl | Verhalten beim Speichern |
|---|---|
| Keine | Nur Cloud-Abfragen |
| Nur Slicer-Paket | CA bei Bedarf herunterladen und prüfen. MQTT bleibt aus oder wird ausgeschaltet. |
| Slicer-Paket und MQTT | CA bei Bedarf aus dem Slicer-Paket laden. Vor dem Aktivieren von MQTT die TLS-Verbindung testen. |
| MQTT beim Druck | Nach dem TLS-Test startet der Empfang, wenn die Cloud für einen ausgewählten Drucker einen aktiven Druck meldet. Bei der ersten Abfrage nach 15 Minuten Leerlauf endet die Verbindung. |
| Lichtstatus beim Verbinden abfragen | Standardmäßig aus. Mit MQTT sendet HA nach bestätigten Abonnements pro unterstütztem Online-Drucker einmal die Statusabfrage 1232. Auch beim Wiederverbinden oder wenn ein Drucker wieder online geht, kann eine neue Abfrage folgen. Sie schaltet kein Licht. |
| Nur MQTT | TLS mit der gespeicherten CA testen. Fehlt sie, fragt HA sie direkt beim Broker auf Port 8883 ab und prüft Kette und Hostnamen über eine zweite TLS-Verbindung. |

Nach der MQTT-Freigabe wählst du zwischen **Immer**, **Nur beim Drucken**, **Beim Drucken oder Trocknen**, **Solange ein Drucker online ist** und **Aus · nur Cloud**. Bei Druck und Trocknung bleibt die Verbindung noch 15 Minuten lang bestehen. In den drei bedingten Modi kannst du die Verbindung per Schalter bis zum Ausschalten oder Neuladen offen halten. Die Taste zum erneuten Verbinden ist auf einen Versuch je fünf Minuten begrenzt und erneuert keine Cloud-Anmeldung. Der Diagnoseexport enthält für Slicing-Berichte des Kontos nur den letzten Empfangszeitpunkt.

Beim **Paketdownload** lädt HA den Paketindex und das Linux-Paket von [Anycubic Slicer Next](https://help.anycubic.com/en/software-and-app/anycubic-slicer-next-linux) per HTTPS. Dafür sind vorübergehend bis zu 250 MiB plus 16 MiB Reserve erforderlich. HA prüft Größe und SHA-256 des Pakets, liest die öffentliche CA mit dem fest vorgegebenen Fingerabdruck und verwirft das Paket ohne Installation. Nur die geprüfte CA bleibt unter `.storage/anyprinthub/cloud-ca.pem`. Die Freigabe für den Paketdownload gilt einmalig. Bei einem Fehler wechselt HA die Quelle nicht automatisch.

Anycubic sieht beim Abruf die öffentliche IP-Adresse. CA-Abruf und TLS-Test senden keine Kontodaten. Auch bei vorhandener CA prüft HA die Zertifikatskette und den Hostnamen am Broker, bevor es die MQTT-Aktivierung speichert. Die eigentliche MQTT-Verbindung prüft beides erneut. Eine bereits geprüfte CA bleibt bei einer TLS-Ablehnung im Cache.

Der Start prüft nur den Cache. Bei fehlender oder beschädigter CA die Optionen erneut öffnen. Ohne erfolgreiche Prüfung bleibt MQTT aus. Es werden weder Clientzertifikat noch privater Schlüssel mitgeliefert. Nur für die MQTT-Verbindung akzeptiert V2 SHA-1-signierte Serverzertifikate und senkt dafür die OpenSSL-Stufe auf 0. CA-Fingerabdruck, Gültigkeit, Hostname und mindestens TLS 1.2 bleiben Pflicht. HTTPS ist nicht betroffen. [Hintergrund und Restrisiko](docs/TLS.md#sha-1-ausnahme-für-mqtt)

**Wenn der Broker die TLS-Verbindung ablehnt**, hat die MQTT-Anmeldung noch nicht begonnen. Lass alle Häkchen leer und bestätige mit **OK**, um die Cloud weiter zu nutzen. Du kannst MQTT später in den Optionen erneut versuchen. Mit der [SHA-1-Ausnahme](docs/TLS.md) gelangen Anmeldung und Abonnements im Praxistest am internationalen Broker.

## Druckassistent und Firmware

- **Restzeit** nutzt die gemeldete Zeit. Bei fehlenden Werten helfen Slicer-Schätzung und bisheriger Fortschritt. Ein ≈ und die Quelle kennzeichnen abgeleitete Zeiten. Während einer Pause entfällt die Endzeit.
- **Warteschlange** erscheint bei gemeldeter Unterstützung. Nur Administratoren können die aktuelle Liste öffnen. Die Auftragsnamen werden dafür weder als Sensoren gespeichert noch in Diagnosen übernommen.
- **Schutzfunktionen** zeigt die vom Gerät gemeldeten Schalter. **KI-Status abfragen** sendet einmalig 1242 und wartet auf die MQTT-Antwort. Die Kamera wird dabei nicht gestartet. Bei unterstützten Geräten stehen Spaghetti- und Fremdkörpererkennung, Empfindlichkeit und automatische Pause bei Spaghetti zur Verfügung. **Nachfüllen** bleibt pro ACE getrennt. **Spülmenge** erscheint nur bei einem gemeldeten Wert.
- Änderungen sind standardmäßig gesperrt. Aktiviere sie bei Bedarf in den AnyPrintHub-Optionen für MQTT. Administratoren mit Gerätezugriff können dann bei verbundener Cloud und MQTT eine Einstellung auswählen, prüfen und bestätigen. Schutz und KI erfordern Leerlauf. Die Spülmenge ist auch bei eindeutig erkanntem laufendem Druck einstellbar. Zu geringe Werte können Farben vermischen. Bei fehlender Bestätigung zuerst am Drucker nachsehen.

Öffne **Druckassistent** in der Druckeransicht, um gemeldete Einstellungen für Filament, Riemen, Schrittverlust, KI und Abschlussfoto zu sehen. „An“ bedeutet, dass die Überwachung eingeschaltet ist. Echte Störungen werden gesondert angezeigt. Bei gemeldeter KI-Steuerung sind die Lichtschalter gesperrt. Die Anzeige übernimmt beim Aufheizen Messwert und Ziel sowie beim Filamentwechsel die gemeldeten Einheiten und Kanäle. Firmware und Updatefortschritt erscheinen getrennt für Drucker und beide ACE, auch als schreibgeschützte Update-Entitäten.

### Firmware aktualisieren

Öffne am gewünschten Drucker **Druckassistent → Firmware → Update prüfen**. Prüfe Druckername, Gerät und Versionen. Nur Administratoren können innerhalb von 60 Sekunden genau eine Installation bestätigen. Erforderlich sind eine Slicer-Sitzung, bestätigte MQTT-Abos, Druckerleerlauf und inaktive Trocknung. Bei unklarer Gerätezuordnung oder Version nutze die Hersteller-App. Das gewählte Gerät kann neu starten. Halte die Stromversorgung aufrecht. Die Annahme eines Auftrags bestätigt noch keine Installation. Prüfe vor jedem neuen Versuch die Version am Gerät, besonders bei einem Verbindungsabbruch. Für den nativen HA-Dialog wähle nach der Sicherheitsprüfung **In Home Assistant fortfahren** und bestätige im selben Zeitfenster. Andere Benutzer und unbeaufsichtigte Aufrufe ohne Freigabe bleiben gesperrt. Die Auftragssperre übersteht HA-Neustarts bis zur Zielversion oder maximal 30 Minuten. Es gibt keinen automatischen Wiederholungsversuch. Die Installation wurde simuliert. Die Geräteabnahme steht aus.

### Dashboard anpassen und prüfen

- **Drucker**, **Darstellung** und **HA-Geräte** speichern Namen, Reihenfolge, Standarddrucker, Anordnung, Messwertgröße, Temperatureinheit für Düse und Druckbett sowie Verknüpfungen pro Browser und Benutzer. Die Standardauswahl gilt beim ersten Öffnen. Externe Steckdosen, Lampen und Kameras öffnen auf Wunsch den HA-Entitätsdialog. Es wird nichts automatisch geschaltet.
- **Filament → Verbrauch** gruppiert gebuchte Gramm nach aktuellem Hersteller, Material, Farbe oder Rolle. Die Einkaufsliste zeigt knappe Rollen und prüft auf gleiches Material und gleiche RGB-Farbe im Lager. Prüfe vor dem Austausch das tatsächliche Produkt.
- **Diagnose** zeichnet bis zu 15 Minuten lang ausgewählte API-Laufzeiten und MQTT-Kategorien im Arbeitsspeicher auf. Du kannst früher stoppen oder die Anzeige aktualisieren. Der Export enthält bis zu 120 Einträge ohne Nachrichteninhalte. Beim Neuladen der Integration endet die Aufzeichnung.
- **Migration → Hinweise** zeigt Unterschiede bei Statuswerten, Dateilisten, Einheiten und Zustandsoptionen. Direkte Verweise in Automationen und Skripten prüfst du je Zuordnung. Vorlagen, YAML und fehlende oder deaktivierte Entitäten bitte zusätzlich prüfen. Der Kurzbericht enthält nur Zähler und Versionsangaben.
- **Installationscheck** prüft Dashboard, lokale Datenbank, Modell, Cloud, MQTT und HA-Sicherungsdaten. Bei fehlender oder über sieben Tage alter Sicherung erscheint ein Hinweis. Eine Wiederherstellung wird dabei nicht getestet. Der Check veröffentlicht keine Beta.


- **Trocknen** bietet je ACE einen Slicer-Richtwert zum Übernehmen an. Bei mehreren Materialien gilt der niedrigste Temperaturvorschlag, bei Gleichstand die kürzere Dauer. Unklare Bestückung verhindert den Vorschlag. Prüfe jede Spule anhand ihrer Herstellerangaben. Erst eine separate Bestätigung startet die Trocknung.
- **Objekte überspringen** fragt als Administrator während eines laufenden Drucks die Dateiinformationen und den aktuellen Stand am Drucker ab. Das erfordert das Slicer-Profil, MQTT und eine passende Firmware. Bereits ausgelassene Teile bleiben markiert. Prüfe die Namen und bestätige erst dann die endgültige Änderung. Bei unklarem Ergebnis den Drucker prüfen. Es gibt keine automatische Wiederholung.
- **Foto speichern** lädt ein Einzelbild des geöffneten Livebilds herunter. Das optionale Abschlussfoto wird einmalig bei einer gemeldeten Fertigstellung im sichtbaren Browser aufgenommen. Lass das Livebild geöffnet. Weder ein Kamerastart im Hintergrund noch eine Cloud-Galerie ist dafür erforderlich.
- **Verbindungsdiagnose → Diagnose herunterladen** exportiert für Administratoren MQTT-Zähler, fehlgeschlagene Statusabfragen und bis zu 30 Zustandswechsel der letzten 15 Minuten für einen Drucker. Der Export enthält keine Namen, Gerätekennungen, Dateipfade oder Rohmeldungen.

## Dashboard

Das **Zahnrad** neben der Glocke öffnet die Einstellungen. Wähle einen Drucker oder öffne dessen Geräteseite in HA. Unter **Kosten** kannst du die Schätzpreise pro Drucker und Browser ändern. **Diagnose** zeigt Cloud und MQTT, **Über AnyPrintHub** die Version und den Änderungsverlauf.

Administratoren sehen außerdem **Kamera** mit App-Status und Updates sowie **Erweitert → Migration** für die Entitätszuordnung. Die Kamera bleibt dabei geschlossen. Bei FDM-Druckern öffnet **Filament** die bestehende Spulenverwaltung. **Verbrauch** trennt den Druckverlauf des gewählten Geräts von den Buchungen aller Rollen des Kontos. Unter **Rollen** findest du den gebuchten Verbrauch je Rolle und kannst Name, Startgewicht, Restgewicht, Warnschwelle und Kilopreis bearbeiten. Für eingelegte Rollen wählst du **Fächer**. Mit **Lagerrolle anlegen** erfasst du Vorrat ohne Fach. Filtere nach Lager oder knappem Restgewicht und ordne die Rolle beim Einlegen einem passenden Fach zu. Eine Gewichtskorrektur zählt nicht als Verbrauch.

Unter **Darstellung** kannst du Bereiche der Druckeransicht einzeln ausblenden und gemeinsam zurücksetzen. Die Auswahl gilt für diesen Browser, HA-Benutzer und Drucker. Der Status bleibt sichtbar. **Diagnose** zeigt Administratoren die Verbindungswechsel der letzten 15 Minuten mit Hinweisen zur Fehlerbehebung.

Das Würfellogo links führt zurück zur Übersicht. Rechts stehen die Integrationsversion und sechs Zeichen der Paketkennung. Die Tabs darunter wechseln zwischen den Ansichten. Bei einer Aktualisierung lädt HA Panel, Card und Videomodul mit derselben neuen Kennung. Offene Tabs einmal neu laden.

- In der Druckeransicht stehen interner Halter und ACE untereinander. Die Zufuhr und der Filamentsensor im Extruder sind getrennte Angaben. Mit „Spulen aktualisieren“ fragst du den Status einmalig ab. Die optionale automatische Abfrage läuft etwa alle drei Minuten. Im Materialeditor gibt es Verläufe in zwei Richtungen und nachleuchtende Profile mit Tag- und Nachtfarbe.
- Die Dateitasten fragen das Stammverzeichnis oder die erste Cloud-Seite ab. Die Sensoren zählen die gelisteten Dateien, `folders` zählt Ordner und `more` zeigt weitere Seiten an. Vor der ersten Abfrage ist der Wert unbekannt. Pfade bleiben ausgeblendet. Aktivierst du **Dateinamen in HA-Sensoren anzeigen** in den Integrationsoptionen, enthält das Attribut `file_names` nach einer Abfrage im Stammverzeichnis bis zu 100 Dateinamen pro Quelle. Beachte `truncated` und `more`. Die Option ist standardmäßig aus. Wer den Sensor lesen darf, sieht die Namen. Sie können in Verlauf und Backups gelangen. Stimmt beim Kobra X die Kennung einer Ordnerantwort nicht überein, zeigt die Card eine eindeutige Liste nur zum Lesen. Bei eigener Antwortkennung vergleicht **Ordner prüfen** eine zweite Liste. Nur im Stammverzeichnis darf der gemeldete Pfad fehlen. Zwei unterschiedliche Antwortkennungen, identische Einträge und ein positiver Zeitstempel sowie eine positive Größe der gewählten Datei sind erforderlich. Die Integration liest den Ordner vor dem bestätigten Vorgang nochmals. Ohne eindeutige Zuordnung bleibt er gesperrt. Bei einer neuen Druckvorbereitung ist die Nivellierung auf unterstützten Geräten vorausgewählt und abwählbar. Bestehende Automationen behalten ihr Verhalten.
- Für extern gestartete Drucke kann die Vorschau die zuletzt in HA zugeordnete Geometrie eine Stunde lang im Arbeitsspeicher wiederverwenden. Drucker, Dateikennung und Name müssen passen. Alternativ lässt sich eine gleichnamige lokale Datei wählen, auch eine `.gcode.3mf` mit einer G-Code-Platte bis 100 MiB. Diese Vorschau startet keinen Upload zur Cloud. Ein Kamerastart bleibt eine separate Aktion.
- Unter **Dateien** kannst du eine geslicte `.3mf` lokal ansehen. Bei mehreren Platten wählst du eine aus. Diese Vorschau erlaubt weder Cloud-Upload noch Druckstart. Ohne G-Code gibt es keine Druckbahnen. Bilder aus dem Verlauf können beim selben Drucker auch bei abweichender G-Code-Endung passen und dienen nur zur Orientierung.
- Beim dauerhaften Speichern mit anschließendem Druck wartet die Aktion bis zu 25 Sekunden auf die bestätigte Datei, das G-Code-Projekt und die Materialzuordnung. Bleibt die Bestätigung aus, kontrolliere die gespeicherte Datei im Dateimanager. Lade sie nicht erneut hoch. Ein Start wird nie automatisch wiederholt.
- Die **Glocke** zeigt pro Drucker bis zu 20 Meldungen seit dem Laden der Integration. Wähle eine Meldung, um den Drucker zu öffnen. Das HA-Ereignis `anyprinthub_event` liefert `entity_id` und `type`. Zu den Druckereignissen unten kommen `print_cloud_start` (Cloud-Auftrag angenommen, Quelle in `source`), `printer_error` (`code`), `drying_ended` (`box`), `filament_missing`, `material_shortage`, `mqtt_lost` und `mqtt_restored`. Für Push-Nachrichten wähle den Empfänger in einer eigenen Automation.
- Unter **Statistik → Druckkosten** hinterlegst du pro Drucker im jeweiligen Browser Filamentpreis je kg oder Harzpreis je Liter, mittlere Leistungsaufnahme und Strompreis. Nur Drucke mit passender Menge und Dauer fließen in die Schätzung ein. Ein Tarifwechsel berechnet auch ältere Drucke neu. Die Werte werden getrennt von Spulenbuchungen geführt. Lokale Adresse und externer Zugriff haben getrennten Browserspeicher.
- Bei Harzdruckern zeigt die Druckansicht gemeldete Belichtungszeiten, Bodenschichten und gegebenenfalls das Harzvolumen. Einstellungen in Photon Workshop bleiben beim Slicer. Neu als **Nur Anzeige** erkannt werden Kobra 2 Plus, Photon M3 Premium, Mono M5, M5s Pro, M7, M7 Max sowie Photon P1 und P1 Max. Das setzt ein vom Konto gemeldetes Gerät mit passender Modellbezeichnung voraus.
- Das HA-Ereignis `anyprinthub_print` enthält `entity_id` und `type` mit `started`, `paused`, `resumed`, `finished`, `failed` oder `cancelled`. Es setzt beobachtete Zustandswechsel voraus. Die Aktionen `anyprinthub.start_printer_diagnostics` und `anyprinthub.export_printer_diagnostics` starten eine 15-minütige Aufzeichnung im Speicher bzw. geben die bereinigten Daten zurück. Für den Export in Automationen eine Antwortvariable setzen.

Öffne **AnyPrintHub** in der HA-Seitenleiste. Die Integration registriert automatisch ein gemeinsames Dashboard für alle eingerichteten Konten. Falls es nach dem Update fehlt, lade die Seite neu. Die Navigation sitzt auf kleinen Bildschirmen unten und übernimmt den Hell- oder Dunkelmodus von HA.

- **Übersicht** zeigt die für dich sichtbaren Drucker mit Status, gemeldeten Temperaturen und Fortschritt. Die Modellbilder von Kobra 3 und Kobra X sind KI-Illustrationen nach den V1-Vorlagen. Die Farbpunkte und die Slotanzeige geben die tatsächlich gemeldete Belegung wieder.
- **Drucker** öffnet die Detailansicht mit Messwerten, Bedienelementen und Vorschau. Die Kamera startet erst nach einem eigenen Klick auf **Livebild starten**. Oben wechselst du den Drucker. Ein Wechsel schließt offene Ansichten und verwirft die aktuelle Dateiauswahl.
- **Spulen** zeigt bei FDM-Druckern Material, Farben, Restmengen und Bestand. Ziehe unter **Dateien** G-Code in die Ablage oder tippe sie an. Für Spulenverwaltung, Dateimanager und native Kamera sind Adminrechte erforderlich. Eine Ordnerabfrage auf Drucker oder USB benötigt eine Bestätigung.
- **Statistik** wertet den lokalen Verlauf des gewählten Druckers aus. Die Erfolgsquote umfasst alle abgeschlossenen Aufträge einschließlich Abbrüchen und Fehlern. Der Monatsvergleich endet mit dem letzten datierten Auftrag. Fehlende Zeit- und Gewichtsdaten bleiben unberücksichtigt. Die Kostenübersicht für Admins verwendet die gebuchten Spulenmengen aller Drucker des aktuellen Kontos.

### Card für eigene Dashboards

Die Card wird direkt von der Integration geladen. Nach der ersten Einrichtung den Browser neu laden. Im Dashboard **Karte hinzufügen → AnyPrintHub** auswählen und den Drucker im Editor festlegen. Es ist kein zusätzliches Paket und kein manueller Ressourceneintrag erforderlich. Bestehende Karten anderer Integrationen bleiben unverändert.

Pro ausgewähltem Drucker gibt es einen Statussensor mit Messwerten als Attributen. Die Card zeigt gemeldete Temperaturen, ACE-2-Pro-Feuchte, Druckfortschritt und Statistik, soweit verfügbar. Cloud- und MQTT-Status werden getrennt angezeigt. MQTT gilt erst nach Bestätigung aller Abonnements als bereit. Im Offline-Zustand werden Messwerte ausgeblendet.

Die Card zeigt Temperatur und unterstützte Feuchtewerte getrennt für ACE 1 (Box-ID 0) und ACE 2 (Box-ID 1). Beim Cloud-Abgleich haben neue MQTT-Messwerte je Box zwei Minuten lang Vorrang. MQTT-Berichte ohne eindeutige Box-ID ändern die ACE-Werte nicht.

Meldet eine Box ihren Trocknungsstatus, zeigt die Card **Aktiv** oder **Aus**. Bei laufender Trocknung erscheinen Solltemperatur, Restlaufzeit und bei eindeutiger Einheit die Gesamtdauer mit Fortschritt. Ein Strich kennzeichnet fehlende Angaben. Beim Kobra X zählt HA eine positive, per MQTT gemeldete Restlaufzeit lokal in Minuten herunter. Die Anzeige ist eine Schätzung bis zum nächsten Bericht. Andere Modelle zeigen die gemeldete Restzeit. Die Anzeige sendet keine Druckerbefehle.

Der Statussensor liefert `dry_status_is_drying` als Wahrheitswert, `dry_status_target_temperature` in °C sowie `dry_status_remaining_time` und `dry_status_total_duration` in Minuten. Für die zweite Box steht jeweils `secondary_` vor dem Namen. Im Zustand **Aus** sind alle drei Zahlen null. Ohne Statusmeldung oder bei einem Offline-Drucker entfallen die Trocknungsattribute.

Die Card zeigt die gemeldete Druckphase über dem Fortschritt, auch bei 0 %. Über MQTT kann sie beispielsweise zwischen dem Aufheizen von Bett und Düse, der automatischen Nivellierung und der Z-Offset-Kalibrierung unterscheiden. Bei verfügbarem Heizsollwert erscheint die Temperatur als Ist → Soll. Das Attribut `job_phase` enthält den einzelnen Schritt. `job_state` bleibt der übergeordnete Zustand für Automationen. Ohne passende Meldung sind kurze Phasen zwischen zwei Cloud-Abrufen möglicherweise nicht sichtbar.

HA ruft die Druckerliste pro Konto nach 60 Sekunden erneut ab. Während Vorbereitung oder Druck verkürzt sich die Wartezeit auf 30 Sekunden. Pausierte und untätige Drucker benötigen regulär nur einmal pro Minute Details, für Offline-Geräte entfällt der Detailabruf. Bei Start, Ende, Abbruch oder einem Wechsel zwischen Leerlauf und Beschäftigung folgt nach etwa 5 Sekunden eine gemeinsame Kontrollabfrage. MQTT-Berichte erscheinen sofort. Die Verbindungsdiagnose zeigt das reguläre Konto-Intervall und den nächsten Abruf. Die regulären Cloud-Abfragen lösen keine Druckerbefehle aus. Die optionalen Statusabfragen am Drucker sind davon unabhängig.

### Druckeransicht, Druckbild und Verlauf

- Tippe auf die Modellillustration, um Drucker, Firmware und verfügbare Materialplätze größer zu sehen. Die schematischen Abbildungen der unterstützten Modelle sind Teil der Card.
- Bei einem laufenden Auftrag zeigt die Card ein vergrößerbares Druckbild, wenn die Cloud dafür ein passendes Bild liefert. HA stellt pro Drucker eine Bildentität **Druckvorschau** bereit. Ohne eindeutige Zuordnung bleibt sie nicht verfügbar. Ein historisches Bild wird auch bei identischem Dateinamen nie ersatzweise verwendet.
- **Druckverlauf** zeigt links den von Anycubic gemeldeten Druckerzähler und rechts die Anzahl lokal gespeicherter Aufträge mit bekanntem Ergebnis. Die Zahlen können voneinander abweichen. Die Cloud liefert für ältere Drucke teilweise keine Einzelaufträge mehr. Eine leere Ansicht erklärt diesen Fall. **Ältere Aufträge** lädt zwölf weitere lokale Einträge. Tippe auf ein Vorschaubild, um es zu vergrößern. „≈“ kennzeichnet eine Slicer-Schätzung.
- **Druckerkamera** öffnet die Vorschau für Admins. Dafür müssen ein bekanntes Modell, eine passende Videofunktion oder erkannte Kamera und eine aktive Cloud-Verbindung vorliegen. Eine ausdrücklich abgemeldete Kamera bleibt ausgeblendet. Die Videofunktion allein bestätigt noch keine angeschlossene Kamera.
- In der **Druckeransicht** wechselst du den Drucker direkt am Seitentitel. Unter Vorschau und Status findest du die Halter und ACE-Einheiten, darunter Geräteinformationen und Verbindungsdiagnose. Im Leerlauf kannst du **Hardware & Licht** aufklappen.
- Im Leerlauf siehst du den Drucker. Beim Direktdruck mit lokalem G-Code wächst das Modell nach Zuordnung zum Auftrag auf einem virtuellen Druckbett. Die Vorschau zeigt abgeschlossene Bahnen in den zugeordneten Slotfarben, ersatzweise in Dateifarben oder Türkis. Künftige Bahnen bleiben transparent. Stützen können sichtbar sein.
- **3D · Simulation** folgt der gemeldeten Schicht. Die Düsenposition innerhalb der Schicht ist simuliert. Aus Druckhöhe abgeleitete Schichten und die Ersatzanzeige anhand des Prozentwerts sind als geschätzt markiert. Fehlende Fortschrittsdaten lassen die Vorschau stehen. Eine Druckpause hält die Animation an.
- Ziehe oder nutze die Pfeiltasten zum Drehen. Zoome mit +/− oder Umschalt+Mausrad. Doppelklick, ↺ oder Pos1 setzt die Ansicht zurück. Die Pausentaste im Modell beeinflusst nur die Simulation. Bei reduzierter Bewegung im Betriebssystem ist die Düsenbewegung zunächst aus. Die 3D-Ansicht im Dateimanager zeigt vor dem Druck das vollständige Modell.
- Wurde der Druck anders gestartet, kannst du bei vorhandenem Auftrag **3D aus lokaler Datei** wählen. Verwende die tatsächlich gedruckte, gleichnamige Datei (.gcode oder .gcode.gz). HA kann den Inhalt allein anhand des Namens nicht verifizieren. HA analysiert sie lokal und hält die Vorschau nur im Arbeitsspeicher. Bei fehlenden Daten bleiben Druckbild oder Symbol. Es wird keine Datei vom Drucker angefordert.
- Bei Kobra 3 und Kobra X prüft die Card über lokales HTTP erst nach dem Klick auf **Livebild starten**, ob die optionale lokale HA-App [AnyPrintHub Camera](addons/anyprinthub_camera/README.md) bereit ist. Fehlt sie, können Admins mit **Kamera-App installieren** die AnyPrintHub-Quelle von GitHub in HA hinzufügen und die App über den Supervisor installieren und starten. Bei gestoppter App genügt **Kamera-App starten**. Danach zum Öffnen der Kamera nochmals **Livebild starten** wählen. Über HTTPS bleibt die direkte Browser-Verbindung aktiv. HTTP überträgt das Video im LAN unverschlüsselt. Während der Einrichtung zeigen ein laufender Balken, die verstrichene Zeit und Häkchen den aktuellen Schritt. Liefert HA den Downloadfortschritt, erscheint zusätzlich der Prozentwert. Ab App 0.2.1 lädt HA das fertige Image für ARM64 oder AMD64. Beim ersten Start holt die App die geprüften Videobibliotheken von Agora. Die Wiedergabe puffert etwa zwei Sekunden. Bei längeren Pausen erscheint **Video wird gepuffert**, bei einem Abbruch **Erneut verbinden**. Nur ein Klick startet eine neue Sitzung.
- Erst **Livebild starten** fordert eine Sitzung über Anycubic an. Die App empfängt verschlüsseltes Agora-Video und leitet es über HA an den Browser weiter. Ohne App über HTTPS öffnen. Andere Modelle behalten den direkten Weg über Agora oder beim Kobra 2 Max auch Kinesis. Bei belegter Cloud wartet die Card bis zu fünf Sekunden. Ein versendeter Kamerastart wird nicht automatisch wiederholt. **Älteren Modus starten** und **Erneut verbinden** lösen jeweils einen weiteren Start aus. Schließen, Druckerwechsel und Ausblenden des Tabs beenden die Wiedergabe. Die Card nutzt weder Mikrofon noch Webcam.
- Wähle im Card-Editor unter **Kamera für Livebild** optional eine HA-Kamera. **HA-Kamera** bzw. **Livebild** öffnet diese unabhängig von der Druckerkamera. Beim Druckerwechsel im Editor wählst du die Kamera neu aus.

### Gerätestatus und Diagnose

Die V5-Übersicht ergänzt Temperaturen, Druckzähler und Geräteinformationen. Sie prüft Modell, Drucker und MQTT-Zuordnung. Bei fehlenden Daten bleiben die bisherigen Cloud-Abfragen verfügbar. Unter **Geräteinformationen** siehst du je nach Modell Bauraum und verfügbare Profile. V2 gleicht die Hardwareauswahl mit den vom Hersteller gemeldeten Werten ab. Eine gemeldete Option allein erlaubt keine Änderung.

Unter **Optionen** kannst du mit MQTT fünf zusätzliche Statusabfragen einzeln einschalten. Alle sind standardmäßig aus. Sie senden ausschließlich Lesebefehle an unterstützte, verbundene FDM-Drucker. Bei bestätigten MQTT-Abonnements fragt V2 Temperatur und Lüfter im Leerlauf ungefähr alle zwei Minuten ab, bei Aktivität etwa alle 30 Sekunden. Kamera, USB und ACE werden etwa alle drei Minuten geprüft. Für Kalibrierung und Extruder gilt das kürzere Intervall bei gemeldeter Aktivität. Verbindungsfehler und Wartezeiten des Servers können Abfragen verzögern.

Die Card zeigt erkannte Geräte, den letzten Videostatus, Kalibrierungsschritt, Extruderzustand und Filamentmeldung, soweit verfügbar. Der Kanalindex folgt der Firmware. Ein Kameracheck startet keinen Stream. Die Anzeige eines Gerätefehlers nutzt die Herstellerbeschreibung und verlinkt verfügbare Anycubic-Hilfe. Fehlende Meldungen bleiben unbekannt. Die Diagnosedatei enthält Abfragezeitpunkte und MQTT-Zähler.

### Lokaler Druckverlauf

Öffne **Druckdetails** am jeweiligen Eintrag für Schichten, Abmessungen, Füllung, Temperaturen und geschätzte Druckzeit. V2 ergänzt verfügbare V5-Daten im Hintergrund im Leerlauf. Aufträge ohne passende Kennung bleiben unverändert. Ein Gesamtzähler allein liefert keine Einzelaufträge.

Die Integration übernimmt nach dem Start verfügbare Cloud-Projekte für die ausgewählten Drucker automatisch. Ein Abgleich folgt nach Auftragsende und regulär alle 15 Minuten. Ein Druckerwechsel oder ein fehlender Cloud-Eintrag löscht keine gespeicherten Aufträge. Die laufende Integration zeigt den lokalen Verlauf auch bei unterbrochener Cloud-Verbindung. Nach einem HA-Neustart muss das Konto zunächst erfolgreich geladen werden.

Die Datei `anyprinthub/history.sqlite3` im HA-Konfigurationsverzeichnis enthält pro Konto und Drucker den zuletzt gemeldeten Zähler und verfügbare Auftragsdaten. Dazu gehören Dateinamen ohne Pfad, Datum, Dauer, Material, Ergebnis und lokal verkleinerte Druckbilder. Laufende Aufträge erscheinen im Verlauf erst mit bestätigtem Ergebnis. Drucker und Aufträge werden intern über abgeleitete Schlüssel zugeordnet. Anmeldedaten und Bildadressen werden nicht gespeichert. Benutzer mit Leserecht auf den Statussensor sehen den Verlauf des Druckers.

Die Daten bleiben bis zur manuellen Entfernung erhalten, auch beim Entfernen der Integration. Plane Speicherplatz ein und schütze die Datei und ihre Sicherungen. Für eine manuelle Sicherung oder Wiederherstellung der Datei zuerst HA Core stoppen. Falls weder ein zuordenbarer Bericht noch ein Cloud-Projekt vorliegt, kann die Integration den Auftrag nicht rekonstruieren.

### Geräteinformationen

Das Symbol neben dem Namen zeigt die Druckerbauart. Ein Würfel steht für eine noch unklare Zuordnung. In der Zubehörübersicht bedeutet ein Häkchen „erkannt“, ein Strich „nicht angeschlossen“ und ein Fragezeichen „noch keine eindeutige Meldung“. Alle Symbole werden lokal mit der Card geladen.

Unter **Geräteinformationen** zeigt die Card Modell, Modellnummer, Druckverfahren und Firmware. Herstellerbezeichnung und technische Nummer stammen aus den Cloud-Daten. Ein selbst vergebener Druckername bestimmt das Modell nicht. Auf der HA-Geräteseite stehen die bekannten Modell- und Firmwaredaten. Der Statussensor und die Integrationsdiagnose enthalten das gefilterte Attribut `device_profile`.

Der Abschnitt **Vom Drucker gemeldete Funktionen** beschreibt die Herstellerangaben. Ob eine Kamera, eine ACE oder ein USB-Speicher angeschlossen ist, wird separat erfasst. **Unbekannt** bedeutet, dass dafür kein eindeutiger aktueller Bericht vorliegt. Die Erkennung sendet keine Druckerbefehle und öffnet keine Kamera. Die Anzeige einer Funktion schaltet keine Steuerung frei.

V2 unterscheidet die Kobra-Varianten, Photon Mono M5s und M7 Pro. Ein Resin-Drucker bekommt eigene Sensoren für gemeldete Belichtungs- und Schichtparameter. Beim Kobra X zählt die interne Halterung separat. Bei unbekannten Modellen bleiben allgemeine Auftragsdaten nutzbar. Neue optionale Sensoren entstehen beim ersten passenden Messwert. Bei einem Firmwarewechsel werden die Eigenschaften erneut ausgewertet. Fehlende Quellen werden nicht aus der HA-Registrierung gelöscht.

### Drucküberwachung und Automationen

Die kompakte Ansicht zeigt im Leerlauf Messwerte und das letzte bestätigte Ergebnis. Bei einem Druck zeigt die Card zusätzlich Auftragsname, Schichten, Laufzeit, Restzeit und voraussichtliches Ende in der HA-Zeitzone. Während einer Pause entfällt die Prognose. Geschwindigkeit, Geschwindigkeitsmodus, Bauteil- und Zusatzlüfter sowie Gehäuselüfterstufe erscheinen bei vorhandenen Daten. Die Integration liest dazu Projektdetails über HTTPS. Bei unbekannten Modi bleibt die Nummer sichtbar.

Auf der Geräteseite stehen separate Sensoren für den Auftrag, Temperaturen, Statistik, Geschwindigkeit und ACE zur Verfügung. Der aktivierte Sensor **Auftragsname** übernimmt den Dateinamen ohne Verzeichnispfad. Je nach Recorder-Einstellungen ist dieser Name im HA-Verlauf und in Sicherungen sichtbar. Der Diagnoseexport der Integration enthält keine Dateinamen. Zusätzliche ACE- und Lüfterentitäten entstehen beim ersten passenden Messwert. Drei Hardware-Details zu Platte und Düse sind zunächst deaktiviert.

Für Benachrichtigungen auf den Wechsel von **Aus** zu **Ein** bei Druck abgeschlossen, Druck abgebrochen oder Druck fehlgeschlagen reagieren. Ein pausierter Auftrag bleibt in Bearbeitung. Ein beschäftigtes Gerät allein belegt keinen Druck. Fehlt die letzte MQTT-Meldung, prüft HA nach dem Wechsel in den Leerlauf bei bis zu drei regulären Abfragen das zuvor beobachtete Projekt. Ohne Bestätigung gibt es keine Erfolgsmeldung. Das Ergebnis bleibt bis zum nächsten erkannten Auftrag im Arbeitsspeicher. Ein Neuladen oder Neustart beendet diese Zuordnung.

### Filamentspulen

Am Kobra X öffnet ein Tipp auf eine belegte Spule mit vollständigen Profildaten die Fachansicht für Administratoren. Bei verknüpften Rollen siehst du die verbleibende Menge, den gebuchten Verbrauch und den Preis je Kilogramm. Unter **Rolle, Hersteller & Restmenge** änderst du deinen lokalen Bestand. **ACE-Fach bedienen** führt zu den bisherigen ACE-Aktionen.

Für manuell bearbeitbare Profile gibt es eine Vorschau mit Hersteller, Material und Farbe. Die lokale Auswahl orientiert sich an den Kobra-X-Profilen für 0,4 mm in AnycubicSlicerNext. Generic ist für PETG verfügbar. Wähle eine eigene Farbe, einen Verlauf mit zwei bis vier Farben oder transparentes Filament. Temperaturhinweise gelten nur für das passende Profil mit gehärteter 0,4-mm-Düse. Sie ändern weder Drucktemperatur noch G-Code.

**Kobra X – Materialprofile am Drucker ändern** ist in den MQTT-Optionen standardmäßig aus. Diese Freigabe betrifft den neuen Profileditor. Zum Speichern im Leerlauf sind Administratorrechte, Gerätezugriff, MQTT, eine aktuelle Belegung und eine Bestätigung erforderlich. Ein unbekanntes oder schreibgeschütztes Profil bleibt gesperrt. Prüfe nach einem Wechsel, ob die lokale Rolle noch zum Fach passt.

Die Card gruppiert Spulen nach Halter und ACE. Jede Spule zeigt Slotnummer, gemeldete Farbe und Material. **Eingezogen** markiert das von der jeweiligen Box gemeldete Fach. Ob dieses Filament gerade gedruckt wird, lässt sich daraus allein nicht ablesen. Ein gestrichelter Kreis mit **Leer** steht für ein leeres Fach, **Unbekannt** für fehlende oder unklare Daten.

| Konfiguration | Interner Halter | ACE 1 | ACE 2 |
|---|---|---|---|
| Kobra X ohne ACE | 1–4 | – | – |
| Kobra X mit ACE | 1–3 und ACE-Zulauf | 4–7 | 8–11, falls vorhanden |
| Andere Modelle mit ACE | – | 1–4 | 5–8, falls vorhanden |

Ein gemeldeter externer Einzelhalter erscheint bei anderen Modellen ohne ACE als Slot 1. Der Füllstandsring zeigt eine Schätzung nur für automatisch erkannte, belegte Spulen der ACE 2 Pro mit gültiger Prozentangabe. Fehlende Werte bleiben ausgeblendet. Die Anzeige liest die regulären Cloud- und MQTT-Berichte und sendet keine Druckerbefehle.

Die drei Sensoren `material_rack_spools`, `ace_spools` und `secondary_ace_spools` entstehen je erkannter Quelle und melden `active`. Bereits registrierte Sensoren melden `unavailable`, wenn die Quelle fehlt oder der Drucker offline ist. Das ersetzt den früheren Zustand `inactive` bei fehlender Quelle. Bestehende Automationen gegebenenfalls anpassen. Für Automationen enthält `spool_info` die Fächer mit `local_slot`, `display_slot`, `spool_loaded`, `fed`, `material_type`, `color` (RGB) und `consumables_percent`. Bei `reserved_by_ace` ist die Anzeigenummer leer. `loaded_slot` ist der lokale Index ab 0, bei -1 ist kein Fach eingezogen. Die tatsächlichen Entitätsnamen stehen auf der HA-Geräteseite.

### Spulenverwaltung

Öffne **Spulen → Drucker** als HA-Administrator, wähle einen belegten Slot und lege die Rolle an. Gib das reine Filamentgewicht ohne Leerrolle an. Bei angebrochenen Rollen kannst du Start- und Restgewicht getrennt erfassen. Warnschwelle und optionaler Preis in €/kg gelten pro Rolle.

- **Einstellungen → Filament → Fächer** führt zur gleichen Verwaltung. Bei einer neuen Rolle werden Material und Farbe aus dem Fach übernommen. Hersteller frei eingeben oder einen Vorschlag wählen. Produkt, eigene Rollen-ID, Durchmesser (Vorgabe 1,75 mm) und Leergewicht gehören zur lokalen Rolle. Die Rollen-ID darf bis zu 32 Zeichen enthalten und beginnt mit einem Buchstaben (A–Z) oder einer Ziffer. Danach sind auch Punkt, Bindestrich und Unterstrich möglich. Leerlassen verwendet die automatische ID. Eine eigene ID muss auch gegenüber archivierten Rollen eindeutig sein. Änderungen behalten alle Buchungen bei.
- **Restgewicht mit Waage ermitteln** zieht das Leergewicht vom gewogenen Gesamtgewicht ab. Prüfe den Wert nach **Übernehmen** und wähle **Lokal speichern**.
- Die Fachliste zeigt, ob eine RFID-Kennung gemeldet wurde. Ändert sich eine Belegung ohne eindeutige Wiedererkennung, wähle **Zuordnung prüfen** und bestätige erst nach Sichtprüfung die passende Rolle oder lege eine neue an. Bis dahin bleibt die Verbrauchsbuchung für das Fach ausgesetzt. Lokale Korrekturen von Material und Farbe ändern kein Druckerprofil. Stimmen Materialien bei der Druckabrechnung nicht überein, prüfe die Buchung manuell.
- **Bestand** durchsucht alle Rollen des Kontos nach Bezeichnung, Hersteller, Produkt, Farbe, Material oder lokaler ID. Ändere das Restgewicht nach dem Wiegen oder buche einen Verbrauch nach. Nur die Verbrauchsbuchung erhöht die Statistik. Gelöste Rollen bleiben im Bestand. Archivierte Rollen lassen sich wiederherstellen.
- Beim Umstecken dieselbe Rolle im neuen Slot auswählen. Ohne eindeutige Chip-ID kann ein Austausch gegen identisches Material unbemerkt bleiben. Artikelnummer, Farbe und Slot sind keine Seriennummern. Eindeutige unterstützte Chip-IDs werden lokal als Prüfwert verknüpft. Doppelte Kennungen führen zu keiner automatischen Zuordnung.
- **Verbrauch** zeigt gebuchte Mengen für heute, den laufenden Monat und seit Einrichtung aller Rollen dieses Kontos. Kosten verwenden den Preis bei der Buchung. Fehlende Preise bleiben offen. Die vorhandenen Drucker-Gesamtzähler haben einen anderen Bezugszeitraum.
- Ein beobachteter Auftrag mit eindeutigem Materialweg wird bei Abschluss einmal mit Slicer-Grammwerten gebucht (≈). Mehrfarbdrucke benötigen die passende Zuordnung aus einem V2-Cloud-Start. Bei einem extern gestarteten Einfarbdruck muss genau eine passende Spule als eingezogen erkannt sein. Bei Abbruch, fehlenden Angaben oder Wechsel während des Drucks Verbrauch prüfen und gegebenenfalls manuell nachtragen. Frühere Drucke verändern neu angelegte Rollen nicht.
- Die Dateiansicht verwendet eindeutige Masseneinheiten oder die vollständige Summe der Farbgewichte. Eine einheitenlose Gesamtzahl gilt nicht automatisch als Gramm. Die Restmenge ist eine Bestandsrechnung und keine Messung.

Die Verwaltung speichert lokal in `anyprinthub/history.sqlite3`. Sichere die Datenbank zusammen mit dem Druckverlauf. Die lokalen Aktionen senden keine Druckerbefehle.

### Hardware und laufender Druck

Unter **Hardware** erscheinen die vom Modell unterstützten Bedienelemente. Die Bilder illustrieren die Auswahl. Maßgeblich sind Material, Durchmesser und Plattentyp. Tippe auf einen Eintrag, wähle den gewünschten Wert und prüfe vor dem Bestätigen den Drucker und beide Werte.

- Beim **Kobra X** sind die gemeldeten Düsen- und Plattenprofile im Leerlauf wählbar. Die Auswahl ändert die Einstellung des Druckers. Prüfe, ob sie zu den tatsächlich montierten Teilen passt.
- **Kameralicht**, **Druckkopflicht** und **Gehäuselicht** erscheinen je nach Ausstattung. Unter **Optionen** kannst du zusammen mit MQTT **Lichtstatus beim Verbinden abfragen** aktivieren. Nach drei Minuten zeigt die Card den letzten bestätigten Zustand mit Uhrzeit. Der aktuelle HA-Lichtstatus bleibt bis zur nächsten Meldung unbekannt. Beim Verbindungsverlust wird der alte Wert verworfen. Das Öffnen der Card sendet keine Abfrage. Ein und Aus sind getrennte Aktionen.
- **Laufenden Druck anpassen** erscheint bei bestätigtem FDM-Druck. Düsen- und Bettsollwerte benötigen gültige Temperaturgrenzen im Auftrag. Für die Geschwindigkeit gelten nur die gemeldeten Modi. Bauteil-, Zusatz- und Gehäuselüfter werden einzeln angeboten, wenn entsprechende Werte vorliegen. Pause, Vorbereitung und Auftragswechsel sperren die Druckregler.

Die Card unterscheidet ausstehende und bestätigte Werte. Prüfe bei fehlender Rückmeldung zuerst das Gerät. Die zusätzlichen HA-Lichter und Auswahllisten sind standardmäßig deaktiviert. Aktivierte HA-Entitäten können Aktionen ohne Card-Bestätigung auslösen. Bisher sind alle Schreibvorgänge nur simuliert getestet.

### Aktionen für Automationen

Wähle in HA **Aktion hinzufügen → AnyPrintHub**, dann genau einen Drucker und einen ganzzahligen Wert. Der Drucker muss online sein und gerade drucken. Für den gewählten Auftrag gelten die gemeldeten Modi, Temperaturgrenzen und verfügbaren Lüfter. Das Slicer- oder Android-Profil und ein aktiver Statussensor sind erforderlich. HA-Aktionen senden ohne zusätzlichen Bestätigungsdialog.

| Aktion unter `anyprinthub` | Eingabe | Bedeutung |
| --- | --- | --- |
| `change_print_speed_mode` | `speed_mode` | Modusnummer aus der Card |
| `change_print_target_nozzle_temperature` | `temperature` | Düse in °C |
| `change_print_target_hotbed_temperature` | `temperature` | Druckbett in °C |
| `change_print_fan_speed` | `speed` | Bauteillüfter in % |
| `change_print_aux_fan_speed` | `speed` | Zusatzlüfter in % |
| `change_print_box_fan_speed` | `speed` | Gehäuselüfter als Stufe |

Beispiel für einen einzelnen Aktionsschritt. Ersetze `DEVICE_ID` über die Geräteauswahl und wähle einen zum Material passenden Wert. Prüfe bei übernommenen V1-Automationen die neue Domain und wähle das Gerät neu. Entferne alte Konto- und Drucker-IDs.

```yaml
action: anyprinthub.change_print_fan_speed
data:
  device_id: "DEVICE_ID"
  speed: 60
response_variable: fan_result
```

Für die Betttemperatur verwendest du stattdessen `anyprinthub.change_print_target_hotbed_temperature` mit z. B. `temperature: 55`, sofern der Auftrag dies erlaubt. Die optionale Antwort enthält den eingegebenen Wert und `status`. Bei `already_reported` meldete der Drucker bereits diesen Wert und es wurde nichts gesendet. `accepted` bestätigt den Cloud-Eingang. Warte vor einer weiteren Änderung auf die Rückmeldung in der Card. Bei unklarer Rückmeldung den Drucker prüfen. Es gibt keine automatische Wiederholung.

### ACE bedienen

Tippe auf **Trocknen**, auf **Nachfüllen** oder auf eine belegte ACE-Spule. Die Card zeigt Drucker und Box sowie bei Spulen die sichtbare Slotnummer und das Fach in der Box. Erst die Bestätigung löst eine Aktion aus. Am Kobra X sind die belegten internen Fächer 1–3 und ohne ACE auch Fach 4 für den Profileditor vorgesehen. Der ACE-Zulauf und externe Einzelhalter bleiben reine Anzeigen.

- **Trocknen** erlaubt in der Alpha 40–55 °C und 30–720 Minuten. Prüfe die Herstellerangaben aller eingelegten Spulen. Als HA-Administrator kannst du eine der vier Vorgaben auswählen und für das gesamte Konto speichern. Das Speichern startet keine Trocknung. **Stoppen** betrifft nur die gewählte Box.
- **Nachfüllen** zeigt die gemeldete Einstellung jeder Box. Prüfe vor dem Einschalten, welche Spulen als Ersatz geeignet sind.
- **Spule** öffnet die Materialauswahl mit Farbpalette und eigener RGB-Farbe für bearbeitbare Fächer. Die Vorschau im Dialog bleibt lokal, bis du die Änderung bestätigst.
- **Einziehen** nur unter Aufsicht verwenden. Halte Abstand zu heißen und beweglichen Teilen. Beobachte den Einzug vor Ort und wähle anschließend **Einzug abschließen**. Der Abschluss wird nie automatisch gesendet. **Zurückziehen** ist nur bei einem eindeutig eingezogenen Filament verfügbar.

Die Steuerung benötigt eine unterstützte Sitzung, HA-Steuerrechte und aktuelle, eindeutige Meldungen. Bei laufendem Druck bleibt nur der Trocknungsstopp verfügbar. Bei fehlender Bestätigung prüfe zuerst das Gerät. Der Cloud-Eingang belegt keine Ausführung. Ein Neustart verwirft den lokalen Einzugsvorgang. In diesem Fall den Vorgang direkt am Gerät prüfen und abschließen.

Pro ACE gibt es zusätzlich vier Vorgabetasten, eine Stopptaste und einen Nachfüllschalter. Diese HA-Entitäten sind standardmäßig deaktiviert. Nach Aktivierung können sie **ohne Dialog** Befehle auslösen. Alle aktiven ACE-Aktionen wurden bisher ausschließlich mit simulierten Antworten getestet.

### ACE-Aktionen in HA

Wähle unter **Aktion hinzufügen → AnyPrintHub** den Drucker, die ACE-Box und das **Fach 1–4 an dieser Box**. Beim Kobra X kann z. B. Slot 9 zum zweiten Fach der zweiten ACE gehören. Die Card zeigt beide Nummern. Der interne Halter und der reservierte Zulauf sind keine ACE-Ziele.

- Neun Materialaktionen für PLA, PLA SE, PETG, ABS, ASA, PC, PA, PACF und HIPS verwenden den HA-Farbwähler. Die Änderung betrifft den Drucker. Prüfe danach die lokale Zuordnung über **Rolle, Hersteller & Restmenge**. Beim bestätigten Wechsel bleiben beide Restgewichte erhalten.
- **Filament einziehen** startet mit ausgeschaltetem **Einzug abschließen**. Prüfe den Einzug vor Ort. Wähle dieselbe Box und dasselbe Fach mit eingeschaltetem Abschluss für den zweiten Schritt. **Filament zurückziehen** verlangt das tatsächlich eingezogene Fach. HA-Aktionen haben keinen zusätzlichen Dialog. Verwende motorische Aktionen nur unter Aufsicht.
- Die Card zeigt die Rückmeldung je Fach. Der Abschluss hat keine eindeutige Geräterückmeldung. Die optionale Antwort `accepted` bestätigt nur den Cloud-Eingang. Keine automatische Wiederholung.
- Beim Umstieg von V1 wähle das Gerät neu. `box_id` ist 0 oder 1, `slot_number` ist auch beim Rückzug erforderlich. `color` enthält drei RGB-Werte. Die Namen der elf Aktionen stehen in der [Migrationsmatrix](docs/MIGRATION.md).

### Materialwarnungen

Der Problemsensor **Filament knapp** meldet, wenn eine zugeordnete Rolle ihre Warnschwelle erreicht oder unterschreitet. Ohne bekannte Restmenge bleibt der Zustand unbekannt. Für Benachrichtigungen in HA auf den Wechsel zu **Ein** reagieren. Bei bekannter Unterdeckung löst jede geprüfte Druckzusammenfassung das Ereignis `anyprinthub_material_shortage` mit `entity_id` und `slots` aus. Jeder Eintrag enthält `slot` und `missing_g`. Empfänger wählst du in deiner Automation selbst.

Bei zu wenig Material schlägt die Card eine Rolle mit dem gleichen Material und ausreichendem Restgewicht für den gesamten Bedarf des Slots vor. Passende Farben werden bevorzugt. Eine andere belegte Position kann zur erneuten Prüfung übernommen werden. Eine Rolle aus dem Bestand zuerst einsetzen und zuordnen. Der Vorschlag löst keinen Wechsel oder Druckstart aus.

### Dateien und Druckvorbereitung

Bei vorhandener Farbliste schlägt die Card anhand von Material, Farbähnlichkeit und bekanntem Restgewicht Spulen vor. Du kannst jede Auswahl ändern oder leeren. Verschiedene Farben erhalten getrennte Vorschläge. Eine abweichende Variante derselben unterstützten Familie wie PLA High Speed für PLA erfordert eine zusätzliche Bestätigung. Prüfe vorher das geslicte Profil. Für PETG statt PLA oder eine unbekannte Materialkombination gibt es keine Freigabe. Automationsaktionen akzeptieren keine abweichenden Varianten.

Die Druckvorprüfung vergleicht gemeldeten Düsendurchmesser und Druckplattentyp mit eindeutigen Dateiangaben. Widersprüche sperren den Start. Fehlende Angaben sind manuell zu prüfen. Die Zusammenfassung zeigt auch den Materialbedarf und den Bestand. Die Auswahl verändert keine Druckparameter.

Öffne **Dateien** als HA-Administrator in der Card des gewünschten Druckers. Die Cloud-Bibliothek gehört zum gesamten Konto. Suche und Sortierung gelten für geladene Dateien. Lade weitere Seiten bei Bedarf. HA lädt Vorschaubilder ohne Weitergabe der Cloud-Sitzung an den Browser. Die Dateiliste bleibt je Verbindung und Gerät maximal zehn Minuten im Arbeitsspeicher verfügbar.

- **Drucker** und **USB** benötigen MQTT und die gemeldete Dateiverwaltung. **Ordner anfordern** sendet für jeden Ordner einen echten Befehl. Ein Bild aus dem Verlauf dient nur zur Orientierung anhand von Gerät und Dateiname.
- Öffne eine Datei für Druckdauer, Verbrauch und Maße, soweit bekannt. Wähle pro Farbe eine belegte Spule mit passendem Material. Ohne Farbliste gib die Reihenfolge aus dem Slicer selbst an. Bei Einzelspulen prüfst du das Material direkt am Drucker.
- Prüfe die angebotenen Druckoptionen. Die Firmware kann Optionen ignorieren. Prüfe bei lokalen Dateien und USB zusätzlich die Eignung für das Modell und den unveränderten Inhalt des Laufwerks.
- **Zusammenfassung** prüft die Auswahl. Erst nach der Sicherheitsbestätigung sendet **Druck jetzt starten** einen echten Auftrag. Die Bestätigung gilt einmalig für 60 Sekunden. HA prüft Gerät, Leerlauf, Spulen und bei Cloud-Dateien erneut die Metadaten. Eine Auftragsannahme bestätigt noch keinen laufenden Druck.

Start ist auf bekannte FDM-Modelle und druckfertige G-Code-Formate begrenzt. Gerätebefehle sind bisher nur simuliert getestet. Verwende sie ausschließlich unter Aufsicht.

### G-Code hochladen oder direkt drucken

Öffne **Dateien → Cloud** und wähle eine Datei aus oder ziehe sie in die Ablagefläche. Die Card überträgt eine druckfertige `.gcode` oder `.gcode.gz` (maximal 100 MiB, entpackt maximal 256 MiB) zunächst nur an HA. Pro Konto kann eine Datei gleichzeitig vorbereitet werden. HA liest Slicer-Kommentare und eingebettete Vorschaubilder lokal. Fehlende Angaben bleiben offen. Diese Prüfung bewertet weder die Sicherheit aller Druckbefehle noch die Eignung des gewählten Profils. Prüfe beides vor dem Start.

- **In Cloud speichern** verlangt eine Bestätigung und speichert die Originaldatei dauerhaft bei Anycubic. Der Drucker erhält dadurch keinen Startauftrag. Prüfe die Datei vor der Übertragung auch auf persönliche Angaben im G-Code.
- **Direktdruck** nutzt die temporäre Ablage von Anycubic. Erst **Druck jetzt starten** überträgt die Datei dorthin und fordert mit dem Druckauftrag die automatische Löschung an. Die tatsächliche Entfernung durch den Anbieter ist noch nicht bestätigt.
- Die Fortschrittsanzeige unterscheidet den Transfer an HA und den Cloud-Upload. **Abbrechen** ist während des Transfers möglich. Bereits abgeschlossene Vorgänge lassen sich dadurch nicht rückgängig machen. Prüfe bei Abbrüchen und unklaren Antworten Cloud und Druckstatus, bevor du es erneut versuchst.
- **Materialbedarf** zeigt je Slot Farbmuster, ungefähren Farbnamen, Material und erwartete Restmenge. Mehrere Farben derselben Rolle werden zusammengezählt. Bekannte Unterdeckung sperrt den Start. Fehlende Bestände selbst prüfen. Die Kostenschätzung berücksichtigt Filamentpreise in €/kg, soweit Gewicht und Preis für alle Rollen vorliegen.
- **Datei löschen** betrifft eine einzelne Datei. Prüfe Speicherort und Namen und bestätige ausdrücklich. Bei Drucker und USB umfasst die Bestätigung eine erneute Ordnerabfrage und bei Übereinstimmung den Löschbefehl. Ohne passende MQTT-Quittung bleibt das Ergebnis offen. Die Cloud-Bibliothek ist kontoweit.

### Dateiaktionen in Home Assistant

Unter **Aktion hinzufügen → AnyPrintHub** wählst du einen Drucker. Dateiaktionen sind für HA-Administratoren und vertrauenswürdige Automationen ohne Benutzerkontext vorgesehen. **Bestätigungen in gespeicherten Automationen gelten bei jedem Lauf.** Aktiviere Druckstarts nur unter Aufsicht mit geprüftem Profil, Material und freiem Druckbett. Löschen ist endgültig.

| Zweck | Aktion unter `anyprinthub` |
| --- | --- |
| Ordner auflisten | `request_file_list_local`, `request_file_list_udisk` |
| Drucker oder USB | `print_file_local`, `print_file_udisk` |
| Hochladen und drucken | `print_and_upload_save_in_cloud`, `print_and_upload_no_cloud_save` |
| Löschen | `delete_file_local`, `delete_file_udisk`, `delete_file_cloud` |

- **Ordner** wird relativ zum jeweiligen Speicher ab dem Stamm angegeben, etwa `/` oder `/Modelle`. Jede Abfrage sendet einen echten Druckerbefehl und braucht MQTT. Eine Antwortvariable erhält `source`, `path`, `count` und `items` mit Name, Ordnermarkierung, Größe und Datum. Dateinamen können in HA-Ablaufspuren stehen.
- **Druck und Löschen** benötigen `confirmed: true`. Gib den genauen Namen mit Endung getrennt vom Ordner an. Für Drucker und USB wird die Liste erneut geprüft. Fehlt eine passende Auftragskennung, bricht der Vorgang ab. Gleiche Metadaten garantieren keinen identischen Inhalt. Bei Cloud-Dateien prüft V2 Name und Datei-ID aus der Detailansicht der Card. Das Löschen betrifft das gesamte Konto.
- **Upload** verwendet die HA-Dateiauswahl für eine einzelne `.gcode`- oder `.gcode.gz`-Datei bis 100 MiB. Jede Ausführung benötigt einen neuen Upload. Die erste Variante speichert dauerhaft, die zweite fordert bei Anycubic die Löschung beim Druckstart an. Bei unklarem Ausgang kann eine Datei im Konto verbleiben.
- **Slotfolge** folgt den Farben im Slicer. Gib z. B. `4, 1` ein oder nutze in YAML `slot_number: [4, 1]`. Beim Einzelhalter leer lassen. Wähle nur unterstützte Optionen. Bekannter Materialmangel sperrt den Start. Bei Drucker- und USB-Dateien fehlen oft Verbrauchswerte. Prüfe diese selbst.
- Eine optionale Antwort meldet `accepted` bei angenommener Druckanforderung oder `deleted` bei bestätigter Löschung. Prüfe den tatsächlichen Start am Gerät. Unklare Ausgänge werden nicht automatisch wiederholt.

### Drucksteuerung in der Alpha

Pro Drucker gibt es drei **standardmäßig deaktivierte** HA-Tasten für Pause, Fortsetzen und Abbrechen. Nach dem Aktivieren kann ein Tastendruck einen realen Auftrag verändern oder abbrechen. Nur in einer beaufsichtigten Testumgebung verwenden. V2 gleicht Gerät, Auftrag und Zustand vor jedem Befehl erneut ab. Bei einem Fehler wird der Befehl nicht wiederholt. Prüfe den tatsächlichen Zustand am Drucker. Getestet wurden simulierte Cloud-Antworten. Die Geräteabnahme der nativen Kamerasitzungen steht noch aus.

### Verbindungsdiagnose

Öffne **Verbindungsdiagnose** unten in der Card. Die Zeitangaben erscheinen in der lokalen Browserzeit. Die letzte erfolgreiche Druckerliste gilt für das Konto, der letzte verwertbare MQTT-Bericht für den ausgewählten Drucker. Ein Strich bedeutet, dass noch kein entsprechender Bericht vorliegt. Bei fehlenden Druckerdetails bleiben verfügbare Listenwerte sichtbar. Der letzte Fehler bleibt nach einer Erholung bis zum nächsten Fehler oder Neuladen sichtbar. Den aktuellen Zustand zeigen die beiden Verbindungsanzeigen.

**Empfangen / ausgewertet** zählt pro Drucker die nach Abo-Bestätigung zugeordneten Nachrichten und davon die mit übernommenen Werten. Auch Quittungen und ungültige Nachrichten zählen beim Empfang. Bei der letzten Nachricht und dem letzten ausgewerteten Bericht stehen jeweils Uhrzeit und Typ. Im HA-Diagnoseexport findest du zusätzlich die Zähler pro Typ. Die Zähler starten beim Laden des Eintrags und bei geänderter Gerätezuordnung neu. Die Diagnose speichert weder Topics noch Rohdaten. Unbekannte Typen erscheinen als `other`.

Die Card zeigt `status/workReport` als **Leerlauf** oder **Beschäftigt**, wenn der Drucker online ist und kein konkreter Auftragsstatus angezeigt wird. Dieser Betriebszustand allein bestätigt keinen Druckauftrag. Die Diagnose sendet keine Druckerbefehle.

Bei einer Server-Wartezeit behält HA die Sitzung und berücksichtigt `Retry-After` sowie Drosselungshinweise in JSON-Antworten. Die Sperre gilt für den betroffenen Eintrag, übersteht das Neuladen und endet spätestens mit dem HA-Neustart. Die Card zeigt den frühesten nächsten Abruf. Die Wartezeit gilt auch für Kontrollabfragen. Bei MQTT-Abbruch greift die Cloud-Abfrage unter Beachtung dieser Wartezeit. Nach einer MQTT-Ablehnung oder einem Zertifikatsfehler gibt es keinen automatischen MQTT-Neuversuch.

Über das Menü des AnyPrintHub-Eintrags in **Einstellungen → Geräte & Dienste** kannst du die Diagnose herunterladen. Der AnyPrintHub-Teil enthält feste Zustands- und Fehlerkategorien, Zeitpunkte in UTC, gegebenenfalls HTTP- und MQTT-Codes sowie Berichtszeiten in der Reihenfolge der Druckerauswahl. HA ergänzt eigene Systeminformationen und verwendet die Eintragskennung im Dateinamen. Prüfe Datei und Dateinamen vor einer Weitergabe.

## Tests

Die [Tests des Kamera-Add-ons](addons/anyprinthub_camera/README.md) laufen separat mit synthetischen Videodaten. Die App gehört nicht zum Installations-ZIP der Integration.

Unter Linux mit Python 3.14 in einer virtuellen Umgebung ausführen.

```sh
python scripts/package.py
python -m unittest discover -s tests -p test_package.py
python -m pip install -r requirements-test.txt playwright
python -m playwright install chromium
python -m unittest discover -s tests -p test_core.py
python -m unittest discover -s tests -p test_transport.py
python -m unittest discover -s tests -p test_password_login.py
python -m unittest discover -s tests -p test_ca_store.py
python -m pytest -q tests/test_ha.py
python tests/card_browser.py
```

Der TLS-Test erzeugt kurzlebige Testzertifikate für eine lokale Verbindung. Für diese Tests sind weder Cloud-Zugangsdaten noch Drucker erforderlich.

Die Paketprüfung erstellt ein ZIP im Speicher und prüft die Dateiliste sowie typische Schlüssel- und Zertifikatsmuster. Mit `python scripts/package.py --output anyprinthub.zip` speicherst du das geprüfte Archiv für eine manuelle Installation im HA-Konfigurationsverzeichnis. Das Skript überschreibt kein vorhandenes Archiv. Prüfe vor einer Weitergabe zusätzlich den tatsächlichen Inhalt gegen lokal verwendete Anwendungsdaten.

[GNU GPL v3](LICENSE)


## Umstieg, Diagnose und Kamera

- Die Übersicht und die Druckeransicht öffnen ohne Kameraabfrage. Erst **Livebild starten** prüft unter HTTP die lokale App. Wenn sie fehlt oder nicht bereit ist, erscheinen Hinweise zur App und zu HTTPS. **Erneut prüfen** startet kein Livebild. Über HTTPS entfällt die App-Prüfung.
- **Zahnrad → Erweitert → Migration** schlägt Präfixe aus der HA-Registrierung vor, auch bei deaktivierten V1-Entitäten. Tippe zum Filtern oder gib ein eigenes Präfix ein. Wähle den passenden Drucker, öffne **Zuordnung prüfen** und suche nach Entitäten oder filtere nach Belegung. Vor Änderungen sichern. Jede Umbenennung erfordert eine Bestätigung und betrifft nur eine V2-Entität mit freier Ziel-ID. Zum Wiederherstellen erneut prüfen und **Rückweg** wählen. Die frühere ID muss frei sein. Die lokale Verlaufsdatenbank speichert die Zuordnungen für den Rückweg. Prüfe Verweise in Automationen, YAML und Dashboards.
- **Verbindungsdiagnose** zeigt Sitzungsoption, letzten Austausch, Lichtabfrage und Verzeichnisergebnisse. Nur bei gespeicherter Erneuerungsberechtigung kann die Slicer-Sitzung nach einer Ablehnung erneuert werden. Ein abgelehnter Auftrag wird nie automatisch wiederholt. Bei abgelaufenem Zugang erneut anmelden.
- **Druckassistent → Firmware** trennt Drucker und beide ACE. Hinweise zu Druck, Trocknung und laufenden Updates beachten. Bei passender Freigabe ist die Einzelinstallation über **Update prüfen** möglich.
- **Harzdruck** bietet die HA-Aktionen `change_print_on_time`, `change_print_off_time`, `change_print_bottom_time` und `change_print_bottom_layers` für M5s und M7 Pro. Nur als Admin bei laufendem Druck, gemeldetem Istwert und ausdrücklicher Bestätigung. Zeiten in Sekunden, Bodenschichten als ganze Zahl. Eingabegrenzen sind lokale Plausibilitätsprüfungen. Vorab das passende Harzprofil in Photon Workshop prüfen. Die Geräteabnahme steht aus.

### Ansichten, Verlauf und Wechsel von V1

- **Einstellungen → Darstellung** bietet Messwerte, Akzentfarben, Rundung und Zahlengröße. Unter **Auf anderen Geräten verwenden** speicherst du die Ansicht pro Drucker im HA-Benutzerprofil. Lade sie auf dem anderen Gerät dort einmal manuell. Namen und verknüpfte HA-Geräte bleiben lokal.
- **Migration → Zuordnung prüfen → YAML für Automationen** liefert kopierbare Bedingungen und Aktionsbeispiele mit aktuellen V2-IDs. Prüfe Platzhalter und passe nach Umbenennungen die Verweise an. Bestehende Automationen bleiben unverändert.
- Die zusätzlichen V1-Sensoren melden `busy`, `available`, `unknown` und für das zuletzt gelesene Hauptverzeichnis `loaded` oder `not loaded`. Erst die Option **Dateinamen** liefert `file_info` mit bis zu 100 Einträgen, Größe in MB und Cloud-Datei-ID oder Pfad und Ordnermarkierung. Die Liste ist für Sensorleser sichtbar. Beachte `truncated`. Die bisherigen V2-Zähler bleiben erhalten.
- **Diagnose → Langzeitdiagnose** zeigt beobachtete Zeiten für die letzten 24 Stunden, 7 oder 30 Tage. Der Zeitraum beginnt mit der Installation. Die Statistik gilt pro Konto, schließt HA-Stillstand und bei MQTT geplante Ruhezeiten aus. CPU bezeichnet den Prozessverbrauch von HA Core in Prozent eines Kerns, RAM das Maximum der Stichproben. Speicherung in der lokalen Verlaufsdatenbank in Stundenblöcken, alle fünf Minuten sowie beim regulären Beenden.
- **Dateien** prüft beim Photon Mono M5s (.pm5s) und Photon Mono M7 Pro (.pwsz) das geslicte Profil im Browser. Vergleiche Schichtdicke, Zeiten und Bodenschichten mit Photon Workshop. Keine Freigabe für einen Druck, keine vollständige Prüfung der Schichtbilder. Zum Start nutze Photon Workshop oder den Drucker.
