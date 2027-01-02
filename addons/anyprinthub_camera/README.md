# AnyPrintHub Camera

Experimentelle, optionale HA-App für die Druckerkameras von Kobra 3 und Kobra X. Sie empfängt Agora-Video auf dem HA-System. Das Dashboard kann H.264 dadurch auch über lokales HTTP darstellen. **Im LAN ist HTTP unverschlüsselt.** Über HTTPS bleibt die direkte Browser-Verbindung aktiv.

## Einrichtung

1. Die passende AnyPrintHub-Integration mit Kameraerkennung installieren. Die App ist ein separates Paket.
2. Den Ordner `anyprinthub_camera` aus dem lokalen Quellpaket nach `local_apps` kopieren. Der [HA-Leitfaden](https://contributors.home-assistant.io/apps/first-app/) beschreibt den Zugriff auf diesen Ordner. Das Ergebnis ist `local_apps/anyprinthub_camera/config.yaml`. Ältere Systeme zeigen dafür die Freigabe `addons`.
3. Unter **Einstellungen → Apps** die verfügbaren Apps neu laden, unter lokalen Apps **AnyPrintHub Camera** installieren und manuell starten. Der lokale Build benötigt Internet, freien Speicher und Zeit für den Compiler. Ein automatischer Start nach Neustarts lässt sich in HA separat aktivieren.
4. Über lokales HTTP als Admin auf **Livebild starten** klicken. Fehlt die App, wird jetzt der Einrichtungshinweis angezeigt. Nach der Einrichtung **Erneut prüfen** wählen und das Livebild ausdrücklich starten. Erst **Livebild starten** fordert die Kamera beim Anbieter an. Schließen, Druckerwechsel oder ein ausgeblendeter Tab beenden die Wiedergabe. Die Erkennung selbst sendet keinen Druckerbefehl.

Die App hat keine eigene Weboberfläche. Ohne HA Supervisor oder bei Problemen HA über HTTPS öffnen. Die App kann unter **Einstellungen → Apps** gestoppt und entfernt werden. Andere Druckerfunktionen sind davon unabhängig.

## Datenweg und Grenzen

- AnyPrintHub prüft den Eintrag `local_anyprinthub_camera` beim Supervisor und die Bereitschaft an der zugewiesenen internen Adresse. Andere App-Namen oder frei eingegebene URLs werden nicht verwendet. Kein freigegebener Hostport, kein Zugriff auf HA-Konfiguration oder Geräte. Der interne Dienst akzeptiert nur die [Gateway-Adresse von HA Core](https://github.com/home-assistant/supervisor/blob/main/supervisor/docker/homeassistant.py).
- Der Browser erhält für den Stream eine einmalige, zwölf Sekunden gültige Freigabe. HA prüft Adminrechte, Drucker und Ansicht erneut. Erst beim authentisierten Abruf fordert HA die Sitzung an. Die Zugangsdaten des Videokanals bleiben auf der Serverseite. Die App übergibt sie per Pipe an einen eigenen kurzlebigen Prozess. SDK-Arbeitsdaten liegen im RAM. Es gibt keine Aufzeichnung.
- Der native Empfänger nutzt die C-Schnittstelle des Agora RTC Server SDK 4.4.33.5. Die beiden Downloads entsprechen den Linux-Paketen des [Agora-Installers 2.4.12](https://pypi.org/project/agora-python-server-sdk/2.4.12/). Der Build prüft ihre SHA-256-Werte. Die proprietären Bibliotheken sind nicht im Quellpaket enthalten. Nutzungs- und Weitergaberechte sind vor einer Veröffentlichung zu klären.
- Unterstützt sind AES-128-GCM2 und AES-256-GCM2 mit 32 Byte Salt sowie H.264 Annex B. Bei fehlender Drucker-UID wird der erste Videopublisher gebunden. FFmpeg übernimmt das Verpacken in fragmentiertes MP4 mit `-c:v copy`. Die erste gemeldete Bildrate wird übernommen, ersatzweise 15 fps. Maximal zwei gleichzeitige Empfänger, einer je Drucker. Kein automatischer Neuversuch.
- Unter ARM64-Emulation getestet. Echte Kameras, Firmwarevarianten, Kompatibilität der Anbieter-Tokens, Sitzungsablauf, CPU und RAM am Raspberry Pi und die Installation über den Supervisor stehen aus.

## English

Copy the local source package folder `anyprinthub_camera` to `local_apps`, reload available apps in **Settings → Apps**, install **AnyPrintHub Camera** and start it manually. Click **Start live view** over local HTTP as an administrator. If prompted, finish setup, select **Check again** and explicitly start live view. Only **Start live view** requests a camera session. HTTP video is unencrypted on the LAN. Use HTTPS for direct playback without this app. No physical camera has been tested.

## Offline-Test

Die [Rust-Simulation](SIMULATION.md) erzeugt die Testbilder für den folgenden Test. Sie ist vom Container getrennt. Das Skript `check_container.py` ersetzt nur die Videolieferung des SDK-Prozesses. Es führt zusätzlich den echten SDK-Selbsttest ohne Kanalbeitritt aus. Docker benötigt ARM64 oder eine entsprechende Emulation. Im Add-on-Ordner ausführen.

```sh
cargo build --release --locked
docker build --platform linux/arm64 -t anyprinthub-camera:arm64 .
docker run --rm --platform linux/arm64 --network none --read-only anyprinthub-camera:arm64 --check
pattern=$(find target/release -name kobra3.h264 -print -quit)
work=$(mktemp -d)
docker run --rm --platform linux/arm64 --network none --read-only \
  --entrypoint /usr/bin/python3 -v "$PWD/check_container.py:/check.py:ro" \
  -v "$PWD/$pattern:/test.h264:ro" anyprinthub-camera:arm64 -IB /check.py > "$work/stream.mp4"
python check_card.py "$work/stream.mp4"
```

Der lokale ARM64-Test unter QEMU lieferte 90 dekodierbare Bilder mit 640 × 360 bei 15 fps. Die Card spielte das Video in Chromium über HTTP ab und brach den Abruf beim Schließen ab. Das unkomprimierte Image belegte rund 178 MiB. Eine Docker-Stichprobe im Leerlauf unter Emulation ergab 58 MiB RAM. Der Emulationsaufwand und die fehlende echte Kanalverbindung schließen eine Hochrechnung auf den Pi aus.
