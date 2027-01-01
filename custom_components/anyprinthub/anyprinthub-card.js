// The integration serves this module. It needs no separate resources or packages.
const tag = "anyprinthub-card";
const sources = hass => Object.values(hass?.states ?? {}).filter(
  s => s.entity_id.startsWith("sensor.") && s.attributes.anyprinthub === true
);
const german = hass => (hass?.language || "en").startsWith("de");
const label = (hass, de, en) => german(hass) ? de : en;

class AnyPrintHubEditor extends HTMLElement {
  setConfig(config) { this.config = config; this.draw(); }
  set hass(value) { this.source = value; this.draw(); }

  draw() {
    if (!this.config || !this.source) return;
    const items = sources(this.source);
    const signature = JSON.stringify([this.source.language, this.config.entity,
      items.map(item => [item.entity_id, item.attributes.friendly_name])]);
    if (signature === this.signature) return;
    this.signature = signature;
    const input = document.createElement("select");
    input.style.cssText = "width:100%;margin:8px 0;padding:12px;background:var(--card-background-color);color:inherit;border:1px solid var(--divider-color);border-radius:8px";
    const caption = document.createElement("label");
    caption.textContent = label(this.source, "Drucker", "Printer");
    input.add(new Option(label(this.source, "Drucker auswählen", "Select printer"), ""));
    for (const item of items) {
      input.add(new Option(item.attributes.friendly_name || item.entity_id, item.entity_id));
    }
    input.value = this.config.entity || "";
    input.onchange = () => {
      if (!input.value) return;
      this.config = { ...this.config, entity: input.value };
      this.dispatchEvent(new CustomEvent("config-changed", {
        detail: { config: this.config }, bubbles: true, composed: true
      }));
    };
    caption.append(input);
    this.replaceChildren(caption);
  }
}

class AnyPrintHubCard extends HTMLElement {
  static getConfigElement() { return document.createElement(tag + "-editor"); }
  static getStubConfig(hass) { return { entity: sources(hass)[0]?.entity_id ?? "" }; }
  getCardSize() { return 4; }
  setConfig(config) {
    if (this.config?.entity !== config.entity) this.shadowRoot?.querySelector("details")?.removeAttribute("open");
    this.config = config;
    this.last = null;
    this.draw();
  }
  set hass(hass) {
    this.source = hass;
    this.draw();
  }

  draw() {
    if (!this.source || !this.config) return;
    const state = this.source.states[this.config.entity];
    const lang = this.source.language || "en";
    if (this.last === state && lang === this.lang && this.rendered) return;
    this.last = state;
    this.lang = lang;
    this.rendered = true;
    const tr = (de, en) => label(this.source, de, en);
    const root = this.shadowRoot || this.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = `
      ha-card { display:block; padding:18px; color:var(--primary-text-color); }
      header,footer { display:flex; align-items:center; flex-wrap:wrap; gap:8px 14px; }
      strong { font-size:1.13rem; overflow-wrap:anywhere; margin-right:auto; }
      .status, footer { font-size:.84rem; color:var(--secondary-text-color); }
      .status::before { content:""; display:inline-block; width:8px; height:8px;
        margin-right:6px; border-radius:50%; background:currentColor; }
      .online::before { background:var(--success-color, #279565); }
      section { margin-top:16px; line-height:1.45; overflow-wrap:anywhere; }
      .phase { font-weight:600; }
      .job { display:flex; flex-wrap:wrap; align-items:baseline; gap:4px 12px; }
      .job b { margin-left:auto; font-variant-numeric:tabular-nums; }
      progress { display:block; width:100%; height:9px; margin-top:6px; accent-color:var(--primary-color); }
      dl { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(126px,100%),1fr));
        gap:14px; margin:16px 0 0; }
      dt { color:var(--secondary-text-color); font-size:.83rem; }
      dd { font-weight:500; margin:3px 0 0; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
      .drying { border-top:1px solid var(--divider-color); padding-top:12px; }
      .drying h4 { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 12px;
        margin:0; font-size:1rem; font-weight:500; }
      .drying h4 span { margin-left:auto; color:var(--secondary-text-color); font-size:.9rem; }
      .drying.active h4 span { color:var(--primary-color); font-weight:600; }
      .drying dl { margin:8px 0 0; }
      footer { border-top:1px solid var(--divider-color); padding-top:12px; margin-top:16px; }
      details { margin-top:10px; font-size:.88rem; }
      summary { cursor:pointer; padding:6px 0; color:var(--primary-color); }
      details dl { margin-top:8px; grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr)); }
    `;
    const card = document.createElement("ha-card");
    const expanded = root.querySelector("details")?.open === true;
    root.replaceChildren(style, card);
    const add = (parent, element, text = "") => {
      const node = document.createElement(element);
      node.textContent = text;
      parent.append(node);
      return node;
    };
    if (!state?.attributes?.anyprinthub) {
      add(card, "span", tr("Kein AnyPrintHub-Drucker verfügbar", "No AnyPrintHub printer available"));
      return;
    }
    const a = state.attributes;
    const on = state.state === "online";
    const head = add(card, "header");
    add(head, "strong", (a.friendly_name || "AnyPrintHub").replace(/^AnyPrintHub /, ""));
    const status = on ? "Online" : state.state === "offline" ? "Offline" : tr("Nicht verfügbar", "Unavailable");
    add(head, "span", status).className = on ? "status online" : "status";
    const number = new Intl.NumberFormat(german(this.source) ? "de" : "en", {maximumFractionDigits: 2});
    const states = {
      printing: tr("Druckt", "Printing"), paused: tr("Pausiert", "Paused"),
      pausing: tr("Druck wird pausiert", "Pausing print"),
      resuming: tr("Druck wird fortgesetzt", "Resuming print"),
      stopping: tr("Druck wird abgebrochen", "Cancelling print"),
      leveling: tr("Nivellierung", "Leveling"), finished: tr("Fertig", "Finished"),
      preheating: tr("Vorheizen", "Preheating"), failed: tr("Fehlgeschlagen", "Failed"),
      cancelled: tr("Abgebrochen", "Cancelled"), slicing: tr("Modell slicen", "Slicing model"),
      downloading: tr("Datei herunterladen", "Downloading file"),
      checking: tr("Druckdatei prüfen", "Checking print file"),
      hotbed_heating: tr("Druckbett aufheizen", "Heating bed"),
      hotbed_cooling_off: tr("Druckbett abkühlen", "Cooling bed"),
      nozzle_heating: tr("Düse aufheizen", "Heating nozzle"),
      nozzle_cooling: tr("Düse abkühlen", "Cooling nozzle"),
      nozzle_cooling_off: tr("Düse abkühlen", "Cooling nozzle"),
      nozzle_wiping: tr("Düse reinigen", "Wiping nozzle"),
      nozzle_purging: tr("Düse spülen", "Purging nozzle"),
      auto_leveling: tr("Automatische Nivellierung", "Automatic leveling"),
      z_offset_calibrating: tr("Z-Offset kalibrieren", "Calibrating Z offset"),
      frequency_sweeping: tr("Vibrationskalibrierung", "Vibration calibration"),
      filament_cutting: tr("Filament schneiden", "Cutting filament"),
      ace_filament_feeding: tr("ACE-Filament zuführen", "Loading ACE filament"),
      ace_filament_unfeeding: tr("ACE-Filament zurückziehen", "Unloading ACE filament"),
      extfilbox_filament_feeding: tr("Externes Filament zuführen", "Loading external filament"),
      extfilbox_filament_unfeeding: tr("Externes Filament zurückziehen", "Unloading external filament")
    };
    const phase = Object.hasOwn(states, a.job_phase) ? states[a.job_phase] :
      Object.hasOwn(states, a.job_state) ? states[a.job_state] : null;
    if (on && (phase || Number.isFinite(a.progress))) {
      const row = add(card, "section");
      const job = add(row, "div");
      job.className = "job";
      add(job, "span", phase || tr("Fortschritt", "Progress")).className = "phase";
      if (Number.isFinite(a.progress)) {
        add(job, "b", number.format(a.progress) + " %");
        const bar = add(row, "progress");
        bar.max = 100;
        bar.value = a.progress;
        bar.setAttribute("aria-label", tr("Druckfortschritt", "Print progress"));
      }
    } else if (on && (a.work_state === "free" || a.work_state === "busy")) {
      add(card, "section", a.work_state === "free" ? tr("Leerlauf", "Idle") : tr("Beschäftigt", "Busy"));
    }
    if (on) {
      const metrics = [
        ["nozzle_temperature", "Düse", "Nozzle"], ["bed_temperature", "Druckbett", "Bed"],
        ["ace_temperature", "ACE 1 · Temperatur", "ACE 1 · Temperature"],
        ["ace_humidity", "ACE 1 · Feuchte", "ACE 1 · Humidity"],
        ["secondary_ace_temperature", "ACE 2 · Temperatur", "ACE 2 · Temperature"],
        ["secondary_ace_humidity", "ACE 2 · Feuchte", "ACE 2 · Humidity"],
        ["print_count", "Drucke", "Prints"], ["total_print_time", "Druckzeit", "Print time"],
        ["total_material_used", "Material", "Material"], ["nozzle_diameter", "Durchmesser", "Diameter"]
      ].filter(([key]) => Number.isFinite(a[key]));
      if (metrics.length) {
        const grid = add(card, "dl");
        for (const [key, de, en] of metrics) {
          const metric = add(grid, "div");
          add(metric, "dt", tr(de, en));
          const hours = key === "total_print_time" && a[key + "_unit"] === "s";
          const value = hours ? a[key] / 3600 : a[key];
          const unit = hours ? "h" : a[key + "_unit"] || "";
          const target = a["target_" + key];
          const heating = (key === "nozzle_temperature" || key === "bed_temperature")
            && Number.isFinite(target) && target > 0 && a["target_" + key + "_unit"] === unit;
          const formatted = number.format(value) + (heating ? " → " + number.format(target) : "");
          add(metric, "dd", (formatted + " " + unit).trim());
        }
      }
    }
    if (on) {
      for (const [prefix, box] of [["dry_status_", 1], ["secondary_dry_status_", 2]]) {
        const active = a[prefix + "is_drying"];
        if (typeof active !== "boolean") continue;
        const row = add(card, "section");
        row.className = active ? "drying active" : "drying";
        const title = add(row, "h4", "ACE " + box + " · " + tr("Trocknung", "Drying"));
        add(title, "span", active ? tr("Aktiv", "Active") : tr("Aus", "Off"));
        if (!active) continue;
        const target = a[prefix + "target_temperature"];
        const minutes = a[prefix + "remaining_time"];
        const grid = add(row, "dl");
        const temp = add(grid, "div");
        add(temp, "dt", tr("Solltemperatur", "Target temperature"));
        add(temp, "dd", Number.isFinite(target) && target > 0 ? number.format(target) + " °C" : "—");
        const time = add(grid, "div");
        add(time, "dt", tr("Restlaufzeit", "Time remaining"));
        const duration = [];
        if (Number.isSafeInteger(minutes) && minutes >= 0) {
          if (minutes >= 60) duration.push(number.format(Math.floor(minutes / 60)) + " h");
          if (minutes % 60 || minutes === 0) duration.push(minutes % 60 + " min");
        }
        add(time, "dd", duration.join(" ") || "—");
      }
    }
    const footer = add(card, "footer");
    const connected = tr("verbunden", "connected");
    const issues = {
      disabled: tr("aus", "off"), connecting: tr("Verbindungsaufbau", "connecting"),
      idle: tr("Warte auf Druckauftrag", "waiting for print"),
      subscribing: tr("Warte auf Bestätigung", "awaiting confirmation"),
      certificate_error: tr("CA prüfen", "check CA"), invalid_auth: tr("Neu anmelden", "sign in again"),
      tls_rejected: tr("TLS-Verbindung abgelehnt", "TLS connection rejected"),
      tls_failed: tr("TLS-Verbindung fehlgeschlagen", "TLS connection failed"),
      rate_limited: tr("Wartezeit", "rate limited"), refused: tr("Abgelehnt", "refused"),
      partial: tr("Druckerdetails fehlen", "missing printer details"),
      cannot_connect: tr("Abfrage fehlgeschlagen", "request failed"),
      wrong_account: tr("Falsches Konto", "wrong account"),
      credentials_error: tr("Zugangsdaten prüfen", "check credentials"),
      unavailable: tr("Nicht verfügbar", "unavailable"), timeout: tr("Zeitüberschreitung", "timeout"),
      disconnected: tr("getrennt", "disconnected")
    };
    const missing = tr("getrennt", "disconnected");
    add(footer, "span", "Cloud · " + (a.cloud_status === "connected" ? connected : issues[a.cloud_status] || missing));
    add(footer, "span", "MQTT · " + (a.mqtt_ready === true && a.mqtt_status === "ready"
      ? connected : issues[a.mqtt_status] || missing));
    const details = add(card, "details");
    details.open = expanded;
    add(details, "summary", tr("Verbindungsdiagnose", "Connection diagnostics"));
    const grid = add(details, "dl");
    const field = (name, value) => {
      const row = add(grid, "div");
      add(row, "dt", name);
      add(row, "dd", value);
    };
    const date = new Intl.DateTimeFormat(german(this.source) ? "de" : "en", {
      dateStyle: "short", timeStyle: "medium"
    });
    const when = value => {
      const stamp = Date.parse(value);
      return Number.isFinite(stamp) ? date.format(stamp) : "—";
    };
    field(tr("Letzte Druckerliste", "Last printer list"), when(a.last_cloud_success));
    if ([30, 60].includes(a.cloud_poll_interval)) {
      field(tr("Cloud-Intervall", "Cloud interval"), a.cloud_poll_interval + " s");
    }
    if (a.mqtt_status !== "disabled") {
      if (a.mqtt_status === "ready" && typeof a.mqtt_subscribed === "boolean") {
        field(tr("Drucker-Abos", "Printer subscriptions"), a.mqtt_subscribed
          ? tr("Bestätigt", "Confirmed") : tr("Nicht bestätigt", "Not confirmed"));
      }
      if (Number.isInteger(a.mqtt_received) && Number.isInteger(a.mqtt_processed)) {
        field(tr("Empfangen / ausgewertet", "Received / processed"),
          number.format(a.mqtt_received) + " / " + number.format(a.mqtt_processed));
        field(tr("Letzter MQTT-Empfang", "Last MQTT message"), when(a.last_mqtt_message));
        if (a.last_mqtt_message_type) field(tr("Nachrichtentyp", "Message type"), a.last_mqtt_message_type);
      }
      field(tr("Letzter MQTT-Bericht", "Last MQTT report"), when(a.last_mqtt_report));
      if (a.last_mqtt_report_type) field(tr("Berichtstyp", "Report type"), a.last_mqtt_report_type);
    }
    if (a.next_cloud_poll) field(tr("Cloud frühestens ab", "Cloud check due"), when(a.next_cloud_poll));
    if (a.mqtt_retry_at) field(tr("MQTT-Neuversuch", "MQTT retry"), when(a.mqtt_retry_at));
    if (a.last_error && Object.hasOwn(issues, a.last_error)) {
      const source = a.last_error_source === "mqtt" ? "MQTT" : "Cloud";
      field(tr("Letzter Fehler", "Last error"), source + " · " + issues[a.last_error]);
      field(tr("Fehlerzeitpunkt", "Error time"), when(a.last_error_at));
    }
    if (Number.isInteger(a.http_status)) field("HTTP", a.http_status);
    if (Number.isInteger(a.mqtt_code)) field(tr("MQTT-Code", "MQTT code"), a.mqtt_code);
  }
}

if (!customElements.get(tag)) {
  customElements.define(tag + "-editor", AnyPrintHubEditor);
  customElements.define(tag, AnyPrintHubCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: tag, name: "AnyPrintHub", description: "Printer, ACE and connection status" });
}
