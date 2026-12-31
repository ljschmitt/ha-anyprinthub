# MQTT am internationalen Anycubic-Broker

Stand 31.12.2026. Cloud-Abfragen funktionieren. Der Broker `mqtt-universe.anycubic.com:8883` hat beim Test keine TLS-Verbindung mit den Sicherheitsvorgaben von V2 zugelassen. MQTT-Anmeldung und Abonnements stehen am echten Broker für V2 weiterhin aus.

## Vergleich

| Variante | Serverprüfung und Clientidentität | Beleg |
|---|---|---|
| [Slicer Next 2.0.0.8 für Windows](https://wiki.anycubic.com/en/software-and-app/new-page-anycubic-slicer-beta%28orca-version%29/anycubic-slicer-next-%28orca-version%29-update-record/v2-0-0-8) | Der untersuchte Paho-C-Zweig übergibt eine Clientidentität. Die Schalter für Serverzertifikat und Hostnamen stehen dort auf 0. | Die Prüfsummen von `cloud_mqtt.dll` und `mqtt_client.dll` entsprechen der statischen Voruntersuchung. Kein Live-Mitschnitt des Slicers. Weitere Prüfungen außerhalb dieses Zweigs sind offen. |
| Lokale V1-Testfassung | Festgelegte CA, Hostnamenprüfung, kein Clientzertifikat. Spezielles MQTT-Kompatibilitätsprofil mit OpenSSL-Stufe 0. | Die drei TLS- und MQTT-Quelldateien auf HA entsprechen der lokalen Testfassung. Der frühere HA-Test protokollierte CONNACK 0, bestätigte Abos und 31 Berichte. |
| V2 | Festgelegte CA, Hostnamenprüfung, kein Clientzertifikat. Unveränderte Python-Vorgaben, im Test OpenSSL 3.5.10 auf Stufe 2. | TLS scheitert vor dem ServerHello. Die V1-Methode zum Laden der CA aus einer Datei lieferte mit dem strengen V2-Kontext im Paho-Transport denselben Fehler wie V2 mit der CA im Speicher. |

Die [Paho-C-Dokumentation](https://eclipse-paho.github.io/paho.mqtt.c/MQTTAsync/html/struct_m_q_t_t_async___s_s_l_options.html) beschreibt die beiden Prüfschalter. V2 benötigt für den getesteten Funktionsumfang keine Slicer-Bibliothek. Die TLS-Tests am echten Broker liefen ohne MQTT CONNECT, Kontodaten oder Druckerbefehle.

V1 und V2 verwenden MQTT 3.1.1, 10 Sekunden Verbindungszeitlimit, 60 Sekunden Keepalive sowie dieselben zwei Druckerabos je Gerät und zwei Slicing-Abos je Konto. Ein Offline-Vergleich mit synthetischen Daten bestätigte bei identischem verschlüsseltem Eingabewert die gleiche Client-ID und das gleiche Anmeldeformat im Slicer-Modus. Das gewählte MQTT-Anmeldeprofil und die Abos werden erst nach dem TLS-Aufbau wirksam.

## Ursache eingrenzen

Die geprüfte öffentliche CA verwendet SHA-256. Der frühere V1-Test vom 30.12. dokumentierte dagegen für das vom Broker präsentierte Serverzertifikat eine SHA-1-Signatur und einen Wildcard-CN ohne DNS-SAN. [OpenSSL](https://docs.openssl.org/3.5/man3/SSL_CTX_set_security_level/) schließt SHA-1-Signaturen bereits auf Sicherheitsstufe 1 aus. [TLS 1.3, Abschnitt 4.2.3](https://www.rfc-editor.org/rfc/rfc8446.html#section-4.2.3) beschränkt die Auswahl von Zertifikaten auf Basis der vom Client angebotenen Signaturalgorithmen.

Im erneuten Test antwortete der Broker mit dem Standardprofil und mit TLS 1.3 allein jeweils mit `handshake_failure`. Ein separater TLS-1.2-Test mit ECDHE und AEAD erhielt `insufficient_security`. Keine Variante erhielt ein ServerHello oder ein Zertifikat. Das ältere Serverzertifikat ist ein plausibler Grund. Nur der Betreiber kann die aktuelle Zertifikatsauswahl und den Ablehnungsgrund bestätigen.

## Sicherer Betrieb und Abnahme

1. Für den laufenden Betrieb stehen die bisherigen HTTPS-Cloud-Abfragen zur Verfügung. Beim Speichern ohne beide Häkchen bleibt MQTT aus. Die Option für den Paketdownload allein bereitet ausschließlich die CA vor.
2. Für den internationalen Broker wird eine mit aktuellen TLS-Clients kompatible Zertifikatskette benötigt, etwa ein mit SHA-256 signiertes Serverzertifikat mit passendem DNS-SAN. Bei Wechsel der CA müssen deren Herkunft und Fingerabdruck sowie die Verwendung des öffentlichen Schlüssels für die Anmeldung separat geprüft werden. Keine automatische Übernahme einer unbekannten CA.
3. Sobald der Betreiber den Zugang bestätigt, in den Optionen MQTT aktivieren. V2 prüft vor dem Speichern die TLS-Verbindung auch mit einer vorhandenen CA. Der MQTT-Client prüft die Verbindung erneut. Nur ein erfolgreicher CONNACK, alle erforderlichen SUBACKs und verwertbare Berichte für die ausgewählten Drucker bestätigen den Live-Betrieb.

Die automatischen Tests decken unter anderem Download, Cache, falschen Hostnamen, Ablehnung, Cloud-Betrieb und vollständigen MQTT-Empfang am lokalen TLS-Testbroker ab. Die Prüfung am internationalen Broker ist davon getrennt.
