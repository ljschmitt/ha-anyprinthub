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
  getCardSize() { return Math.max(4, Math.ceil((this.shadowRoot?.querySelector("ha-card")?.offsetHeight || 0) / 50)); }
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
      .run { border-radius:14px; padding:14px; background:var(--secondary-background-color,#8881);
        background:color-mix(in srgb,var(--primary-color,#1688ab) 7%,transparent); }
      .run h3 { margin:0 0 8px; font-size:1.04rem; font-weight:600; line-height:1.3; }
      .run dl { grid-template-columns:repeat(auto-fit,minmax(min(99px,100%),1fr)); gap:10px; }
      .run .motion { border-top:1px solid var(--divider-color,#8884); padding-top:10px; }
      .phase { font-weight:600; }
      .run .phase { color:var(--primary-text-color); }
      .run progress { height:10px; margin-top:8px; }
      .previous { font-size:.86rem; color:var(--secondary-text-color); }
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
      .materials { border-top:1px solid var(--divider-color, #8884); padding-block:14px 4px; }
      .materials h4 { margin:0; font-size:.98rem; font-weight:600; }
      .materials header { gap:4px 10px; }
      .materials .feed { margin-left:auto; font-size:.8rem; font-weight:600; padding:2px 8px;
        border-radius:12px; background:color-mix(in srgb,var(--primary-color,#1688ab) 15%, transparent); }
      .conditions { margin-top:3px; color:var(--secondary-text-color); font-size:.86rem; }
      .slots { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:5px; margin-top:10px; }
      .slot { position:relative; border:1px solid transparent; text-align:center; min-width:0;
        padding:7px 1px 5px; border-radius:12px; font-size:.8rem; line-height:1.35; }
      .slot.fed { border-color:var(--primary-color,#1688ab);
        background:color-mix(in srgb,var(--primary-color,#1688ab) 9%,transparent); }
      .spool { width:min(94%,62px); aspect-ratio:1; display:grid; place-items:center;
        border-radius:50%; margin:0 auto 6px; box-sizing:border-box; }
      .measured { background:conic-gradient(var(--primary-color,#1688ab) var(--fill),#8883 0); }
      .coil { width:84%; aspect-ratio:1; border-radius:50%; display:grid; place-items:center;
        background:repeating-radial-gradient(circle,#fff2 0 1px,#0001 1px 2px,transparent 2px 3px),
          linear-gradient(140deg,#fff3,transparent 45%,#0002),var(--filament,#90969d);
        box-shadow:inset 0 0 0 1px #7777,0 0 0 2px var(--ha-card-background,var(--card-background-color,#fff)); }
      .spool b { display:grid; place-items:center; width:55%; aspect-ratio:1; border-radius:50%;
        font-size:.86rem; font-variant-numeric:tabular-nums; background:var(--card-background-color,#fff);
        color:var(--primary-text-color,#20252c); box-shadow:0 0 0 1px #8887; }
      .slot.empty,.slot.unknown,.slot.link { color:var(--secondary-text-color); }
      .slot:not(.full) .coil { background:none; box-shadow:none; outline:1.5px dashed #8889; }
      .slot:not(.full) b { background:none; box-shadow:none; color:inherit; }
      .slot.link .coil { outline-style:solid; border-radius:30%; }
      .slot.link b { font-size:1.15rem; }
      .slot small { display:block; font-size:.78rem; color:var(--secondary-text-color); margin-top:2px; }
      .materials .drying { border:0; margin-top:8px; padding:0; }
      .materials .drying h4 { font-size:.86rem; font-weight:500; }
      @media (forced-colors:active) { .slot.fed { outline:2px solid Highlight; } }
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
    const terminal = ["finished","cancelled","failed"].includes(a.job_state);
    const active = !terminal && (phase || Number.isFinite(a.progress));
    if (on && active) {
      const row = add(card, "section");
      row.className = "run";
      if (a.job_name) add(row, "h3", a.job_name).dir = "auto";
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
      const show = (pairs, cls) => {
        if (!pairs.length) return;
        const dl = add(row, "dl");
        dl.className = cls;
        for (const [label, value] of pairs) {
          const cell = add(dl, "div");
          add(cell, "dt", label);
          add(cell, "dd", value);
        }
      };
      const timing = [], motion = [];
      const valid = value => Number.isFinite(value) && value >= 0;
      const duration = minutes => {
        const n = Math.round(minutes);
        return Math.floor(n / 60).toString().padStart(2, "0") + ":" + String(n % 60).padStart(2, "0") + " h";
      };
      if (valid(a.job_current_layer) || valid(a.job_total_layers)) {
        const layer = n => valid(n) ? number.format(n) : "—";
        timing.push([tr("Schicht", "Layer"), layer(a.job_current_layer) + " / " + layer(a.job_total_layers)]);
      }
      if (valid(a.job_time_elapsed)) timing.push([tr("Verstrichen", "Elapsed"), duration(a.job_time_elapsed)]);
      if (valid(a.job_time_remaining)) timing.push([tr("Verbleibend", "Remaining"), duration(a.job_time_remaining)]);
      if (a.job_state !== "paused" && a.job_eta && Number.isFinite(Date.parse(a.job_eta))) {
        const eta = new Date(a.job_eta);
        const locale = german(this.source) ? "de-DE" : "en-US";
        const opts = {timeZone:this.source.config?.time_zone};
        const day = new Intl.DateTimeFormat(locale, {...opts, day:"numeric",month:"short",year:"numeric"});
        const otherDay = day.format(eta) !== day.format(new Date());
        const fmt = new Intl.DateTimeFormat(locale, {...opts, hour:"2-digit", minute:"2-digit",
          ...(otherDay ? {day:"numeric", month:"short"} : {})});
        timing.push([tr("Fertig um", "Est. finish"), fmt.format(eta)]);
      }
      show(timing, "timing");
      const speed = [];
      if (valid(a.print_speed_pct)) speed.push(number.format(a.print_speed_pct) + " %");
      if (a.job_speed_mode) speed.push(/^\d+$/.test(a.job_speed_mode)
        ? tr("Modus ", "Mode ") + a.job_speed_mode : a.job_speed_mode);
      if (speed.length) motion.push([tr("Geschwindigkeit", "Speed"), speed.join(" · ")]);
      for (const [key, de, en] of [["fan_speed_pct","Bauteillüfter","Part fan"],
          ["aux_fan_speed_pct","Zusatzlüfter","Auxiliary fan"],["box_fan_level","Gehäuselüfter","Chamber fan"]]) {
        if (valid(a[key])) motion.push([tr(de,en), key === "box_fan_level"
          ? tr("Stufe ", "Level ") + number.format(a[key]) : number.format(a[key]) + " %"]);
      }
      show(motion, "motion");
    } else if (on) {
      const last = terminal ? a.job_state : a.last_job_result;
      if (a.work_state === "free" || a.work_state === "busy") {
        add(card, "section", a.work_state === "free" ? tr("Leerlauf", "Idle") : tr("Beschäftigt", "Busy"));
      }
      if (Object.hasOwn(states, last)) {
        add(card, "div", tr("Letzter Druck · ", "Last print · ") + states[last]).className = "previous";
      }
    }
    const groups = on ? a.filament : null;
    if (on) {
      const metrics = [
        ["nozzle_temperature", "Düse", "Nozzle"], ["bed_temperature", "Druckbett", "Bed"],
        ["ace_temperature", "ACE 1 · Temperatur", "ACE 1 · Temperature"],
        ["ace_humidity", "ACE 1 · Feuchte", "ACE 1 · Humidity"],
        ["secondary_ace_temperature", "ACE 2 · Temperatur", "ACE 2 · Temperature"],
        ["secondary_ace_humidity", "ACE 2 · Feuchte", "ACE 2 · Humidity"],
        ["print_count", "Drucke", "Prints"], ["total_print_time", "Druckzeit", "Print time"],
        ["total_material_used", "Material", "Material"], ["nozzle_diameter", "Durchmesser", "Diameter"]
      ].filter(([key]) => Number.isFinite(a[key])
        && (active || a.work_state !== "free" || !["print_count","total_print_time","total_material_used"].includes(key))
        && !(key.startsWith("ace_") && groups?.ace_spools)
        && !(key.startsWith("secondary_ace_") && groups?.secondary_ace_spools));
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
    if (on && !active && a.work_state === "free") {
      const summary = [];
      if (Number.isFinite(a.print_count)) summary.push(number.format(a.print_count) + tr(" Drucke", " prints"));
      if (Number.isFinite(a.total_print_time) && a.total_print_time_unit === "s")
        summary.push(number.format(a.total_print_time / 3600) + " h");
      if (Number.isFinite(a.total_material_used) && a.total_material_used_unit === "kg")
        summary.push(number.format(a.total_material_used) + " kg");
      if (summary.length) add(card, "section", summary.join(" · ")).className = "previous";
    }
    if (on) {
      const boxSections = {};
      for (const [key, box] of [["material_rack_spools", 0], ["ace_spools", 1], ["secondary_ace_spools", 2]]) {
        const group = groups?.[key];
        if (!Array.isArray(group?.spool_info) || !group.spool_info.length) continue;
        const slots = group.spool_info.slice(0, 4);
        const section = add(card, "section");
        section.className = "materials";
        const heading = add(section, "header");
        const name = box ? "ACE " + box : group.source === "external"
          ? tr("Externer Halter", "External holder") : tr("Interner Halter", "Internal rack");
        add(heading, "h4", name);
        const fed = slots.find(s => s?.fed && s.spool_loaded && !s.reserved_by_ace);
        if (fed) add(heading, "span", tr("Eingezogen", "Fed") + " · " + fed.display_slot).className = "feed";
        if (box) {
          boxSections[box] = section;
          const prefix = box === 1 ? "ace_" : "secondary_ace_";
          const conditions = [];
          for (const [field, title] of [["temperature", tr("Temperatur", "Temperature")],
            ["humidity", tr("Feuchte", "Humidity")]]) {
            const k = prefix + field;
            if (Number.isFinite(a[k])) conditions.push(title + " " + number.format(a[k]) + " " + (a[k + "_unit"] || ""));
          }
          if (conditions.length) add(section, "div", conditions.join(" · ")).className = "conditions";
        }
        const tray = add(section, "div");
        tray.className = "slots";
        tray.setAttribute("role", "list");
        tray.setAttribute("aria-label", name);
        for (const s of slots) {
          if (!s || typeof s !== "object") continue;
          const mode = s.reserved_by_ace ? "link" : s.spool_loaded === true ? "full"
            : s.spool_loaded === false ? "empty" : "unknown";
          const tile = add(tray, "div");
          tile.className = "slot " + mode + (s === fed ? " fed" : "");
          tile.setAttribute("role", "listitem");
          const wheel = add(tile, "div");
          wheel.className = "spool";
          const coil = add(wheel, "div");
          coil.className = "coil";
          add(coil, "b", mode === "link" ? "↳" : s.display_slot ?? "?");
          const label = mode === "link" ? tr("ACE-Zulauf", "ACE feed") : mode === "empty" ? tr("Leer", "Empty")
            : mode === "unknown" ? tr("Unbekannt", "Unknown") : s.material_type || tr("Belegt", "Occupied");
          add(tile, "span", label);
          const text = [name, tr("Fach ", "Bay ") + s.local_slot, label];
          if (mode === "full") {
            if (Array.isArray(s.color) && s.color.length === 3 &&
                s.color.every(n => Number.isInteger(n) && n >= 0 && n <= 255)) {
              const rgb = s.color.join(", ");
              coil.style.setProperty("--filament", "rgb(" + rgb + ")");
              text.push("RGB " + rgb);
            } else {
              text.push(tr("Farbe unbekannt", "Color unknown"));
            }
            const fill = s.consumables_percent;
            if (Number.isFinite(fill) && fill >= 0 && fill <= 100) {
              wheel.style.setProperty("--fill", fill + "%");
              wheel.classList.add("measured");
              add(tile, "small", number.format(fill) + " %");
              text.push(tr("Füllstand ", "Fill level ") + number.format(fill) + " %");
            }
          }
          if (s === fed) text.push(tr("Eingezogen", "Fed"));
          if (mode !== "link") text.splice(1, 0, "Slot " + s.display_slot);
          tile.title = text.join(" · ");
          tile.setAttribute("aria-label", tile.title);
        }
      }
      for (const [prefix, box] of [["dry_status_", 1], ["secondary_dry_status_", 2]]) {
        const active = a[prefix + "is_drying"];
        if (typeof active !== "boolean") continue;
        const row = add(boxSections[box] || card, "section");
        row.className = active ? "drying active" : "drying";
        const title = add(row, "h4", (boxSections[box] ? "" : "ACE " + box + " · ") + tr("Trocknung", "Drying"));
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
