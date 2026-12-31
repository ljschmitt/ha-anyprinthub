# AnyPrintHub

**Deine Any cubic-Drucker in Home Assistant**

[English](README.en.md) · [Entwicklungsplan](#nächste-schritte) · [Tests](#tests)

Unabhängiges Community-Projekt für Anycubic-Drucker. Diese V2 entsteht in einem eigenen Repository. Der Entwicklungsstand `2.0.0-alpha.1` ist noch kein veröffentlichtes Installationspaket. Für den laufenden Betrieb bleibt [Anycubic Cloud](https://github.com/ljschmitt/hass-anycubic_cloud_v3) verfügbar.

## Was bereits funktioniert

Der optionale Lesemodus beobachtet einen vorhandenen Drucker in derselben Home-Assistant-Instanz. Er legt pro ausgewähltem Drucker einen eigenen Statussensor an. Der Sensor zeigt online, offline oder bei fehlender Quelle nicht verfügbar. Solange der Drucker online ist, erscheinen erkannte Werte als Attribute.

- Druckphase, Fortschritt, Düsen- und Betttemperatur
- Temperatur der ersten und zweiten ACE sowie gemeldete Luftfeuchtigkeit der ersten ACE
- Druckanzahl, Gesamtdruckzeit und Materialverbrauch mit den Einheiten der Quelle
- Plattentyp, Düsenmaterial und Durchmesser

Der Beobachter verwendet die Geräteregistrierung. Er liest weder Zugangsdaten noch Druckdateien, startet keine zweite Sitzung und sendet keine Befehle. Er ändert keine bestehenden Entitäten. Die Aktualität hängt von der Quelle ab. Ein Online-Status bestätigt keine MQTT-Verbindung.

## Isoliert ausprobieren

Nur für eine separate Entwicklungsinstanz mit einem eingerichteten Drucker der bisherigen Integration und aktiviertem Online-Sensor. Ohne diese Quelle kann der Lesemodus noch keine Drucker anzeigen. Für die automatischen Tests genügt eine leere Testumgebung.

1. Kopiere ausschließlich `custom_components/anyprinthub` in den entsprechenden Ordner der Testinstanz. Lass den bisherigen Integrationsordner unverändert.
2. Starte die Testinstanz neu. Wähle **Einstellungen → Geräte & Dienste → Integration hinzufügen → AnyPrintHub**.
3. Wähle einen Drucker. Prüfe den neuen Sensor unter **Entwicklerwerkzeuge → Zustände**. Wiederhole die Auswahl für weitere Drucker.
4. Zum Entfernen lösche nur den AnyPrintHub-Eintrag.

## Nächste Schritte

1. Eigenständigen Cloud-Zugang und MQTT mit einem freigegebenen Anmeldeweg entwickeln. Die Zustandslogik für Verbindungsversuche und bestätigte Abonnements ist bereits isoliert testbar. Sie ist noch mit keinem Broker verbunden.
2. Druckerfunktionen anhand bestätigter Daten erkennen. Schreibzugriffe erfordern eigene Tests pro Modell und Zubehör.
3. Panel und integrierte Card ergänzen und einen reversiblen Umstieg für Geräte, Entitäten und bestehende Dashboards erproben.

Die Alpha enthält keine automatische Migration, keine direkte Herstelleranmeldung und keine Druckersteuerung. Die bisherigen Anwendungszugangsdaten und privaten Schlüssel werden nicht übernommen.

## Tests

Die Kernlogik läuft ohne Netzwerk und ohne Home Assistant unter Python 3.14.

```sh
python -m unittest discover -s tests -p test_core.py -v
```

Der TLS-Test baut lokale Verbindungen mit synthetischen SHA-1-Zertifikaten auf und benötigt zusätzlich `openssl`. Anycubics MQTT-Zertifikate sind mit SHA-1 signiert. Nur der dafür vorgesehene TLS-Kontext senkt deshalb die OpenSSL-Stufe auf `SECLEVEL=0`. CA, Gültigkeit und Hostname werden weiterhin geprüft, TLS 1.2 ist das Minimum. Der Kontext ist noch mit keinem Broker verbunden. Zertifikate und Schlüssel sind nicht enthalten.

```sh
python -m unittest discover -s tests -p test_tls.py -v
```

Der HA-Test verwendet synthetische Drucker in einer separaten Linux-Testumgebung mit Python 3.14.

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q tests/test_ha.py
```

Bitte keine Tokens, Kennwörter, Rohprotokolle, Gerätekennungen oder privaten URLs in Issues hochladen.

[GNU GPL v3](LICENSE)
