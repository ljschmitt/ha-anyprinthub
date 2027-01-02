# AnyPrintHub Camera

Experimentelle, optionale HA-App für die Druckerkameras von Kobra 3 und Kobra X. Sie empfängt Agora-Video auf dem HA-System. Das Dashboard kann H.264 dadurch auch über lokales HTTP darstellen. **Im LAN ist HTTP unverschlüsselt.** Über HTTPS bleibt die direkte Browser-Verbindung aktiv.

## Einrichtung

1. In AnyPrintHub als Administrator über lokales HTTP beim Kobra 3 oder Kobra X **Livebild starten** wählen.
2. Fehlt die App, **Kamera-App installieren** wählen. Home Assistant fügt die [Projektquelle](https://github.com/ljschmitt/ha-anyprinthub/tree/feature/anyprinthub-v2-migration) hinzu, lädt das fertige Image für ARM64 oder AMD64 und startet die App. Du siehst die Schritte und die verstrichene Zeit. Bei einer gestoppten App **Kamera-App starten** wählen.
3. Auf **AnyPrintHub Camera bereit** warten. Wenn du zwischendurch die Ansicht geschlossen hast, prüfe unter **Einstellungen → Apps** den Status. **Erneut prüfen** öffnet keine Kamera.
4. Zum Ansehen **Livebild starten** wählen. Schließen, Druckerwechsel oder ein ausgeblendeter Tab beenden die Wiedergabe. Den automatischen App-Start nach einem Neustart kannst du in den HA-App-Einstellungen aktivieren.

Eine bereits manuell unter `local_apps` installierte App hat Vorrang. Beim Entfernen der App bleibt die Projektquelle im App-Katalog, bis du sie dort entfernst.

**Updates** findest du für die Katalogversion unter **Einstellungen → Apps → AnyPrintHub Camera**. Wähle **Aktualisieren**, sobald eine neue Version verfügbar ist. Die App startet dabei neu. Öffne das Livebild anschließend bei Bedarf erneut. Ein Neustart von HA Core ist dafür nicht erforderlich.

Die App hat keine eigene Weboberfläche. Ohne HA Supervisor oder bei Problemen HA über HTTPS öffnen. Die App kann unter **Einstellungen → Apps** gestoppt und entfernt werden. Andere Druckerfunktionen sind davon unabhängig.

## Datenweg und Grenzen

- AnyPrintHub prüft den lokalen Eintrag `local_anyprinthub_camera` oder `990d50b7_anyprinthub_camera` mit der vollständigen Projektquelle beim Supervisor und die Bereitschaft an der zugewiesenen internen Adresse. Andere App-Namen oder frei eingegebene URLs werden nicht verwendet. Kein freigegebener Hostport, kein Zugriff auf HA-Konfiguration oder Geräte. Der interne Dienst akzeptiert nur die [Gateway-Adresse von HA Core](https://github.com/home-assistant/supervisor/blob/main/supervisor/docker/homeassistant.py).
- Der Browser erhält für den Stream eine einmalige, zwölf Sekunden gültige Freigabe. HA prüft Adminrechte, Drucker und Ansicht erneut. Erst beim authentisierten Abruf fordert HA die Sitzung an. Die Zugangsdaten des Videokanals bleiben auf der Serverseite. Die App übergibt sie per Pipe an einen eigenen kurzlebigen Prozess. SDK-Arbeitsdaten liegen im RAM. Es gibt keine Aufzeichnung.
- Der native Empfänger nutzt die C-Schnittstelle des Agora RTC Server SDK 4.4.33.5. Die beiden Downloads entsprechen den Linux-Paketen des [Agora-Installers 2.4.12](https://pypi.org/project/agora-python-server-sdk/2.4.12/). Das Image enthält den kompilierten Empfänger ohne die proprietären Bibliotheken. Beim ersten Start lädt die App diese direkt von Agora. SHA-256-Prüfsummen sichern den Download und die Dateien im lokalen App-Speicher. Folgestarts prüfen und verwenden den Cache. Die App legt dort keine Kamerasitzungen ab.
- Unterstützt sind AES-128-GCM2 und AES-256-GCM2 mit 32 Byte Salt sowie H.264 Annex B. Bei fehlender Drucker-UID wird der erste Videopublisher gebunden. Maximal zwei gleichzeitige Empfänger, einer je Drucker. Kein automatischer Neuversuch.
- Ab 0.2.2 tritt die App dem Agora-Kanal wie der Slicer mit der Rolle `host` bei. Dadurch ist der Empfänger im Kanal sichtbar. Die App abonniert ausschließlich Video und veröffentlicht weder Bild noch Ton. FFmpeg versieht die Bilder beim Empfang mit Zeitstempeln und verpackt sie ohne erneutes Kodieren in fragmentiertes MP4. Das vermeidet einen zu schnellen Verbrauch des Puffers bei abweichender Bildrate.
- Die Images werden auf ARM64 und AMD64 mit einem synthetischen Testvideo geprüft. Der HTTP-Player puffert etwa zwei Sekunden. Bei längerem Stillstand erscheint ein Pufferhinweis. Ein Verbindungsabbruch erfordert einen erneuten Klick.

## English

Over local HTTP, select **Start live view** as an administrator. Choose **Install camera app** to add the AnyPrintHub GitHub repository, download and start the prebuilt app via Supervisor. Progress shows the current step and elapsed time. The app downloads and verifies Agora libraries on first use and caches them locally. Video buffers for about two seconds before playback. Use **Start camera app** for an existing stopped app. A manually installed local copy takes priority. Only **Start live view** requests a camera session after setup. HTTP video is unencrypted on the LAN. Use HTTPS for direct playback without this app. Playback tests use synthetic video.

For catalog installations, open **Settings → Apps → AnyPrintHub Camera** and select **Update** when available. Only the app restarts. Reopen the live view afterwards.

Since 0.2.2 the receiver joins as a visible Agora host like the slicer, subscribes only to video and publishes no tracks. The remuxer timestamps frames on arrival to handle cameras whose delivery rate differs from the advertised rate.

## Offline-Test

Die [Rust-Simulation](SIMULATION.md) erzeugt die Testbilder für den folgenden Test. Sie ist vom Container getrennt. Das Skript `check_container.py` liefert die 15-fps-Testdaten mit zehn Bildern pro Sekunde, prüft die Zeitstempel im MP4 und führt den echten SDK-Selbsttest ohne Kanalbeitritt aus. Docker benötigt ARM64 oder eine entsprechende Emulation. Im Add-on-Ordner ausführen.

```sh
cargo build --release --locked
docker build --platform linux/arm64 -t anyprinthub-camera:arm64 .
docker run --rm --platform linux/arm64 -v camera-check:/data anyprinthub-camera:arm64 --check
docker run --rm --platform linux/arm64 -v camera-check:/data --network none --read-only anyprinthub-camera:arm64 --check
pattern=$(find target/release -name kobra3.h264 -print -quit)
work=$(mktemp -d)
docker run --rm --platform linux/arm64 --network none --read-only \
  --entrypoint sh -v camera-check:/data -v "$PWD/check_container.py:/check.py:ro" \
  -v "$PWD/$pattern:/test.h264:ro" anyprinthub-camera:arm64 -ec '
  export LD_LIBRARY_PATH=$(ls -d /data/anyprinthub-sdk/*)
  exec setpriv --reuid=65534 --regid=65534 --clear-groups /usr/bin/python3 -IB /check.py
  ' > "$work/stream.mp4"
python check_card.py "$work/stream.mp4"
```

Der lokale ARM64-Test unter QEMU mit dem Empfänger aus 0.2.2 lieferte 90 dekodierbare Bilder mit 640 × 360 in rund neun Sekunden. Die Card spielte das Video in Chromium über HTTP ab und brach den Abruf beim Schließen ab.
