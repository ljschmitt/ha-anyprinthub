# AnyPrintHub

**Deine Any cubic-Drucker in Home Assistant**

[English](README.en.md) · [Einrichtung](#einrichtung) · [Dashboard](#dashboard) · [Tests](#tests)

Unabhängiges Community-Projekt für Anycubic-Drucker. Diese Entwicklungsversion der V2 (`2.0.0-alpha.1`) hat einen eigenen Cloud-Client und eine integrierte Dashboard-Card. Der bisherige Beobachter entfällt. Es werden keine Geräte, Zugangsdaten, Entitäten oder Karten aus der Vorgängerintegration übernommen.

**Für die Entwicklung in einer getrennten Testinstanz.** Noch kein reguläres Release. Ein freigegebener allgemeiner Anwendungszugang für diese Integration ist offen. Ohne passende Anwendungsdaten endet die Einrichtung vor dem ersten Netzwerkzugriff. Die automatisierten Tests verwenden synthetische Antworten.

## Einrichtung

1. Kopiere `custom_components/anyprinthub` in den entsprechenden Ordner einer separaten Home-Assistant-Testinstanz ab Core 2026.10. Verwende für Tests ein separates Konto. Parallel angemeldete Clients desselben Kontos können einander verdrängen. Lass die produktive Installation unverändert.
2. Stelle nur für diese Anwendung freigegebene Anwendungsdaten in `<config>/.storage/anyprinthub/application.json` bereit. Die lokale JSON-Datei enthält die Zeichenketten `app_id` und `app_secret` für die Cloud-Signatur. Für die Passwortanmeldung ist zusätzlich eine passende OAuth-`client_id` erforderlich. Diese Angaben gehören nicht zum persönlichen Druckerkonto. Beschränke den Dateizugriff auf Home Assistant und schütze die Sicherungen. Keine Zugangsdaten ins Repository oder in Issues kopieren.
3. Starte die Testinstanz neu. Öffne HA über HTTPS und wähle **Einstellungen → Geräte & Dienste → Integration hinzufügen → AnyPrintHub**. Falls du die frühe V2-Beobachterfassung installiert hast, entferne in der Testinstanz zuerst nur ihren AnyPrintHub-Eintrag.
4. Nutze einen gültigen Access-Token oder, falls verfügbar, E-Mail und Passwort. Zusätzliche Browserprüfungen, CAPTCHA und MFA benötigen den offiziellen Anmeldeweg. Das Passwort wird nicht gespeichert. HA speichert den Cloud-Sitzungstoken, die Kontokennung, die ausgewählten Druckerkennungen und die MQTT-Entscheidung lokal.
5. Wähle die Drucker aus. Für reine Cloud-Abfragen lass das MQTT-Häkchen leer. Die Entscheidung lässt sich in den Integrationsoptionen ändern.

Die Anmeldung überprüft das Konto, bevor ein Eintrag übernommen wird. Bei erneuter Anmeldung müssen Konto und vorhandene Zuordnung erhalten bleiben. Eine neue Sitzung kann eine erneute Anmeldung erforderlich machen. Automatische OAuth-Erneuerung ist noch nicht implementiert.

### MQTT und Zertifikate

Nach ausdrücklicher Zustimmung prüft HA den lokalen Cache. Falls nötig, ruft es die öffentliche CA beim internationalen Anycubic-Broker auf Port 8883 ab. Der Betreiber sieht dabei die öffentliche IP-Adresse. Die erste TLS-Verbindung dient ausschließlich der Prüfung der angebotenen Kette. Der fest vorgegebene SHA-256-Fingerabdruck muss passen. Eine zweite Verbindung prüft Kette und Hostnamen, bevor HA die CA atomar speichert. Erst die separate MQTT-Verbindung sendet Anmeldedaten.

Der Start prüft nur den Cache. Bei fehlender oder beschädigter CA die Optionen erneut öffnen. Ohne erfolgreiche Prüfung bleibt MQTT aus. Es werden weder Clientzertifikat noch privater Schlüssel mitgeliefert. Die V2 senkt das TLS-Sicherheitsniveau nicht ab. Ältere Serverzertifikate können deshalb abgelehnt werden.

## Dashboard

Die Card wird direkt von der Integration geladen. Nach der ersten Einrichtung den Browser neu laden. Im Dashboard **Karte hinzufügen → AnyPrintHub** auswählen und den Drucker im Editor festlegen. Es ist kein zusätzliches Paket und kein manueller Ressourceneintrag erforderlich. Bestehende Karten anderer Integrationen bleiben unverändert.

Pro ausgewähltem Drucker gibt es einen Statussensor mit Messwerten als Attributen. Die Card zeigt gemeldete Temperaturen, ACE-2-Pro-Feuchte, Druckfortschritt und Statistik, soweit verfügbar. Cloud- und MQTT-Status werden getrennt angezeigt. MQTT gilt erst nach Bestätigung aller Abonnements als bereit. Im Offline-Zustand werden Messwerte ausgeblendet.

Die Alpha sendet keine Druckerbefehle. Druckstart, ACE-Steuerung, Platten- und Düsenwechsel, Kamera und ein separates Panel sind nicht enthalten. Die Anzeige allein bestätigt keine vollständige Unterstützung aller Modelle oder Regionen.

## Tests

Unter Linux mit Python 3.14 in einer virtuellen Umgebung ausführen.

```sh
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

[GNU GPL v3](LICENSE)
