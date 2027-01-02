## 0.2.2

**Deutsch**

- Das Livebild über lokales HTTP nutzt das tatsächliche Empfangstempo der Kamera. Das verhindert regelmäßige Pufferpausen bei einer abweichenden Bildrate.
- Die Kamera-App tritt dem Videokanal wie der Slicer bei. Sie empfängt ausschließlich Video und sendet weder Bild noch Ton.
- Das Update startet nur die App neu. Öffne ein laufendes Livebild danach erneut.

**English**

- Local HTTP video now follows the incoming frame rate to prevent periodic buffering when the advertised rate differs.
- The receiver joins the video channel like the slicer. It subscribes only to video and publishes no audio or video.
- Only the app restarts during the update. Reopen any active live view afterwards.

## 0.2.1

- Vorgefertigte Images für ARM64 und AMD64. Die Videobibliotheken werden beim ersten Start geladen und geprüft.
- Prebuilt images for ARM64 and AMD64. Video libraries are downloaded and verified on first startup.
