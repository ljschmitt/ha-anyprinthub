# AnyPrintHub V2

## Verbindlicher Projektauftrag

AnyPrintHub ist der vollständige, eigenständige Nachfolger von `hass-anycubic_cloud_v3` (V1). Die Abnahme verlangt mindestens vollständige funktionale Gleichwertigkeit mit V1 für sämtliche dort unterstützten Druckermodelle und vollständige Druckersteuerung. Aktuelle Grenzen der Alpha sind offene Arbeit. Ein Beobachter, eine dauerhafte Brücke oder ein auf Messwerte begrenztes Produkt erfüllt den Auftrag nicht.

- V2 besitzt einen eigenen Anycubic-Cloud-Client, Authentifizierung, Sitzungsverwaltung, MQTT über TLS und Steuerungslogik. Installation, Einrichtung, Betrieb, Aktualisierung und Wiederherstellung müssen ohne V1, dessen Dateien, Entitäten, Sitzungen oder Dienste funktionieren.
- V1 ist die technische Migrationsreferenz. Übernimm bewährte Geschäftslogik, Modellbesonderheiten und Regressionstests. Verbessere Architektur, Stabilität, Wartbarkeit und Fehlerbehandlung. Prüfe neue Abweichungen anhand der Referenz.
- Priorisiere eigenständige Cloud-Kommunikation, Authentifizierung, Sitzungen und MQTT vor dem weiteren Ausbau der Bedienoberfläche. Verfolge die Steuerung, alle Modelle und die übrigen Funktionen in der [Migrationsmatrix](docs/MIGRATION.md). Aktualisiere Status, Tests und Abnahmelücken bei Änderungen.
- Implementiere alle sicher und autorisiert realisierbaren Verbindungsfunktionen. Bewahre Anwendungsdaten außerhalb von Git und Installationspaketen auf. Trenne lokale Testfreigaben von öffentlicher Bereitstellung. Übernimm weder fremde Sitzungen noch private Slicer-Schlüssel.
- Dokumentiere für jede blockierte Funktion die konkrete technische Ursache, den Nachweis, sichere gleichwertige Alternativen und die ausstehende Abnahme. Arbeite alle unabhängigen Aufgaben weiter ab. Ein Blocker verkleinert weder das Ziel noch den Umfang.

## Entwicklung und Verifikation

Lies zuerst [Projektplan](docs/PLAN.md), [README](README.md) und den [Testablauf](.github/workflows/checks.yml). Der Plan unterscheidet den Stand der Alpha von den nächsten Arbeitsschritten.

Falls vorhanden, enthält `.codex-local/START.md` die lokalen Referenzpfade und Testbefehle für diesen Arbeitsplatz.

- Arbeite in diesem Checkout. `hass-anycubic_cloud_v3` und `hass-anycubic_card` dienen als Referenz. V2 benötigt weder eine bestehende V1-Installation noch eine zweite Card. Keine automatische Übernahme von Konten, Geräten oder Entitäten.
- Die produktive HA-Installation bleibt bei der Entwicklung unverändert. Verwende synthetische Testdaten und für Praxistests eine getrennte Instanz mit eigenem Testkonto. Keine echten Druckerbefehle als Funktionstest ohne konkreten Auftrag.
- Halte Anwendungsdaten, private Schlüssel, Sitzungen, persönliche Ziele, Kennungen, Diagnosen und Exporte aus Git, Tests, Ausgaben und Paketen heraus. Prüfe vor einem Push oder Release auch Testdaten und Paketinhalt. Keine alten Zertifikate oder Zugangsdaten aus V1 kopieren.
- Cloud muss ohne MQTT funktionieren. MQTT und CA-Abruf brauchen Zustimmung. Erst bestätigte Abonnements bedeuten Einsatzbereitschaft. Hostnamen- und Zertifikatsprüfung beibehalten.
- Technische Schlüssel bleiben stabil und englisch. Pflege Konfigurationsdialoge und die integrierte Card auf Deutsch und Englisch. Prüfe bei Änderungen an Messwerten auch Sensor, Card und Offline-Anzeige.
- Aktualisiere bei geänderter Einrichtung oder Bedienung beide READMEs. Gleiche bei einer Versionsänderung `Version`, `manifest.json` und die READMEs ab. Keine getrennte Card-Version veröffentlichen.
- Prüfe Änderungen mit den passenden Tests aus dem Workflow. Der lokale Windows-Test mit Kompatibilitätshilfen ergänzt die Linux-Prüfung. Trenne im Ergebnis simulierte Tests von tatsächlich beobachtetem Geräteverhalten.
