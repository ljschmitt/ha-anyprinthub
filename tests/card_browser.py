"""Exercise the shipped frontend in a disposable browser with synthetic states."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"), headless=True)
        page = browser.new_page(viewport={"width": 320, "height": 660})
        page.route("**/*", lambda route: route.abort())
        errors = []
        page.on("pageerror", lambda e: errors.append(e.name))
        page.set_content('<style>ha-card {background:white}</style>')
        script = Path("custom_components/anyprinthub/anyprinthub-card.js").read_text(encoding="utf-8")
        for _ in range(2):
            page.add_script_tag(content=script, type="module")
        page.wait_for_function("() => !!customElements.get('anyprinthub-card')")
        page.evaluate("""() => {
          const type = customElements.get("anyprinthub-card");
          window.card = new type();
          const entity_id = "sensor.test";
          window.display = (language, state, extra) => {
            const attributes = {anyprinthub:true, friendly_name:"AnyPrintHub Test <img>",
              cloud_status:"connected", mqtt_status:"subscribing", ...extra};
            card.hass = { language, states: {
              [entity_id]:{entity_id, state, attributes},
              "sensor.other":{entity_id:"sensor.other",attributes:{}}
            }};
          };
          document.body.append(card);
          display("de", "online", {ace_temperature:22,ace_temperature_unit:"°C",
            ace_humidity:34,ace_humidity_unit:"%",progress:0,total_print_time:5400,
            total_print_time_unit:"s",job_state:"leveling"});
          card.setConfig(type.getStubConfig(card.source));
        }""")
        card = page.locator("ha-card")
        content = card.inner_text()
        assert "34 %" in content and "22 °C" in content and "0 %" in content
        assert "1,5 h" in content and "Nivellierung" in content
        assert "MQTT · Warte auf Bestätigung" in content
        assert page.locator("img").count() == 0
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""display("de", "online", {ace_humidity:34,ace_humidity_unit:"%",
            secondary_ace_temperature:25,secondary_ace_temperature_unit:"°C",
            secondary_ace_humidity:0,secondary_ace_humidity_unit:"%"})""")
        assert card.locator("dt", has_text="ACE 1 · Feuchte").locator("+ dd").inner_text() == "34 %"
        assert card.locator("dt", has_text="ACE 2 · Feuchte").locator("+ dd").inner_text() == "0 %"
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate('display("en","online",{secondary_ace_humidity:45,secondary_ace_humidity_unit:"%"})')
        assert "ACE 2 · Humidity" in card.inner_text() and "ACE 1" not in card.inner_text()
        page.evaluate("""display("de","online",{dry_status_is_drying:true,dry_status_target_temperature:50,
            dry_status_remaining_time:474,secondary_dry_status_is_drying:false,
            secondary_dry_status_target_temperature:42,secondary_dry_status_remaining_time:10})""")
        boxes = card.locator(".drying")
        assert boxes.count() == 2
        assert all(t in boxes.first.inner_text() for t in
                   ("ACE 1 · Trocknung", "Aktiv", "Solltemperatur", "50 °C", "Restlaufzeit", "7 h 54 min"))
        assert "ACE 2 · Trocknung" in boxes.last.inner_text() and "Aus" in boxes.last.inner_text()
        assert not boxes.last.locator("dd").count() and not boxes.locator("button").count()
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""display("en","online",{secondary_dry_status_is_drying:true,
            secondary_dry_status_remaining_time:0})""")
        assert boxes.count() == 1
        assert all(t in boxes.first.inner_text() for t in
                   ("ACE 2 · Drying", "Active", "Target temperature", "—", "Time remaining", "0 min"))
        page.evaluate('display("de","online",{dry_status_is_drying:"unknown",dry_status_remaining_time:3})')
        assert not boxes.count()
        page.locator("summary").click()
        page.wait_for_function("() => card.shadowRoot.querySelector('details').open")
        page.evaluate("""display("de","online",{job_state:"preheating",job_phase:"auto_leveling",
            progress:0,cloud_poll_interval:30,nozzle_temperature:143,nozzle_temperature_unit:"°C",
            target_nozzle_temperature:215,target_nozzle_temperature_unit:"°C"})""")
        content = card.inner_text()
        assert all(t in content for t in ("Automatische Nivellierung", "0 %", "143 → 215 °C", "30 s"))
        assert "Vorheizen" not in content and page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate('display("en","online",{job_state:"preheating",job_phase:"hotbed_heating"})')
        assert "Heating bed" in card.inner_text() and "Preheating" not in card.inner_text()
        page.evaluate('display("de","online",{job_phase:"nozzle_heating"})')
        assert "Düse aufheizen" in card.inner_text()
        page.evaluate("""display("de", "offline", {
            cloud_status:"rate_limited", mqtt_status:"timeout",
            last_cloud_success:"2026-01-02T10:00:00Z", last_mqtt_report:"invalid",
            next_cloud_poll:"2026-01-02T10:05:00Z", mqtt_retry_at:"2026-01-02T10:01:00Z",
            last_error_source:"mqtt",last_error:"timeout",last_error_at:"2026-01-02T10:00:30Z"
        })""")
        content = card.inner_text()
        assert "Cloud · Wartezeit" in content and "MQTT-Neuversuch" in content
        assert "Letzter Fehler" in content and "Zeitüberschreitung" in content
        assert "Invalid Date" not in content and "—" in content
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate('display("en", "online", {mqtt_status:"ready",mqtt_ready:true})')
        content = card.inner_text()
        assert "Humidity" not in content and "MQTT · connected" in content
        assert "Last MQTT report" in content and "Last error" not in content
        page.evaluate("""display("de","online",{mqtt_status:"ready",mqtt_ready:true,work_state:"free",
            mqtt_received:4,mqtt_processed:2,mqtt_subscribed:true,last_mqtt_message_type:"ack",
            last_mqtt_report_type:"status/workReport",last_mqtt_message:"2026-01-02T10:01:00Z"})""")
        content = card.inner_text()
        assert all(t in content for t in ("Leerlauf", "Bestätigt", "4 / 2", "ack", "status/workReport"))
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""display("en","online",{mqtt_status:"ready",work_state:"busy",
            mqtt_received:0,mqtt_processed:0,mqtt_subscribed:false})""")
        assert all(t in card.inner_text() for t in ("Busy", "Not confirmed", "Received / processed", "0 / 0"))
        page.evaluate('display("de","online",{mqtt_status:"tls_rejected",last_error_source:"mqtt",last_error:"tls_rejected"})')
        content = card.inner_text()
        assert "Cloud · verbunden" in content and "MQTT · TLS-Verbindung abgelehnt" in content
        assert "CA prüfen" not in content
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.locator("summary").click()
        page.evaluate("""display("de","offline",{progress:95,work_state:"busy",ace_humidity:31,secondary_ace_humidity:32,
            dry_status_is_drying:true,secondary_dry_status_is_drying:false,
            job_phase:"nozzle_heating",mqtt_status:"disconnected"})""")
        content = card.inner_text()
        assert "Offline" in content and "MQTT · getrennt" in content
        assert "ACE" not in content
        assert all(text not in content for text in ["NaN", "invalid duration", "95", "31", "Beschäftigt", "Düse aufheizen"])
        page.evaluate("""() => {
          const editor = card.constructor.getConfigElement();
          document.body.append(editor);
          editor.hass = card.source;
          editor.setConfig({});
          editor.addEventListener("config-changed", event => window.pick = event.detail.config.entity);
        }""")
        assert page.locator("select option").count() == 2
        page.locator("select").select_option("sensor.test")
        assert page.evaluate("window.pick") == "sensor.test"
        assert page.evaluate("customCards.length") == 1
        assert not errors, errors
        browser.close()
        print("Card render, updates, offline, editor, duplicate load and narrow viewport passed")


if __name__ == "__main__":
    main()
