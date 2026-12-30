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
      section { margin-top:16px; }
      progress { display:block; width:100%; height:9px; margin-top:6px; accent-color:var(--primary-color); }
      dl { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(126px,100%),1fr));
        gap:14px; margin:16px 0 0; }
      dt { color:var(--secondary-text-color); font-size:.83rem; }
      dd { font-weight:500; margin:3px 0 0; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
      footer { border-top:1px solid var(--divider-color); padding-top:12px; margin-top:16px; }
    `;
    const card = document.createElement("ha-card");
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
      leveling: tr("Nivellierung", "Leveling"), finished: tr("Fertig", "Finished"),
      preheating: tr("Vorheizen", "Preheating"), failed: tr("Fehlgeschlagen", "Failed")
    };
    if (on && (states[a.job_state] || Number.isFinite(a.progress))) {
      const row = add(card, "section", states[a.job_state] || tr("Fortschritt", "Progress"));
      if (Number.isFinite(a.progress)) {
        add(row, "b", " · " + number.format(a.progress) + " %");
        const bar = add(row, "progress");
        bar.max = 100;
        bar.value = a.progress;
        bar.setAttribute("aria-label", tr("Druckfortschritt", "Print progress"));
      }
    }
    if (on) {
      const metrics = [
        ["nozzle_temperature", "Düse", "Nozzle"], ["bed_temperature", "Druckbett", "Bed"],
        ["ace_temperature", "ACE-Temperatur", "ACE temperature"],
        ["ace_humidity", "Luftfeuchtigkeit", "Humidity"],
        ["secondary_ace_temperature", "ACE 2 · Temperatur", "ACE 2 · Temperature"],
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
          add(metric, "dd", (number.format(value) + " " + unit).trim());
        }
      }
    }
    const footer = add(card, "footer");
    const connected = tr("verbunden", "connected");
    const issues = {
      disabled: tr("aus", "off"), connecting: tr("Verbindungsaufbau", "connecting"),
      subscribing: tr("Warte auf Bestätigung", "awaiting confirmation"),
      certificate_error: tr("CA prüfen", "check CA"), invalid_auth: tr("Neu anmelden", "sign in again"),
      rate_limited: tr("Wartezeit", "rate limited"), refused: tr("Abgelehnt", "refused")
    };
    const missing = tr("getrennt", "disconnected");
    add(footer, "span", "Cloud · " + (a.cloud_status === "connected" ? connected : issues[a.cloud_status] || missing));
    add(footer, "span", "MQTT · " + (a.mqtt_ready === true && a.mqtt_status === "ready"
      ? connected : issues[a.mqtt_status] || missing));
  }
}

if (!customElements.get(tag)) {
  customElements.define(tag + "-editor", AnyPrintHubEditor);
  customElements.define(tag, AnyPrintHubCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: tag, name: "AnyPrintHub", description: "Printer, ACE and connection status" });
}
