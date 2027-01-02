// The integration serves this module. It needs no separate resources or packages.
const tag = "anyprinthub-card";
// Use HA's admin-only Supervisor API. Never take a repository or app ID from printer data.
const cameraSource = "https://github.com/ljschmitt/ha-anyprinthub#feature/anyprinthub-v2-migration";
const cameraRepo = "990d50b7";
const cameraApp = cameraRepo + "_anyprinthub_camera";
let cameraSetup;
export async function cameraAppInfo(hass) {
  if (!hass.user?.is_admin) throw Error();
  const get=endpoint=>hass.callWS({type:"supervisor/api",endpoint,method:"get",timeout:10});
  const {addons}=await get("/addons");
  const local=addons.find(a=>a.slug==="local_anyprinthub_camera");
  const app=local || addons.find(a=>a.slug===cameraApp);
  if (!app) return null;
  if (!local && (await get("/store/repositories/"+cameraRepo)).source!==cameraSource) throw Error();
  return app;
}

export async function downloadDiagnostics(hass,entity_id) {
  if (!hass.user?.is_admin) throw Error();
  const report=await hass.callWS({type:"anyprinthub/assistant",action:"diagnostics",entity_id});
  const blob=new Blob([JSON.stringify(report,null,2)],{type:"application/json"});
  const link=document.createElement("a");
  link.href=URL.createObjectURL(blob);
  link.download="anyprinthub-diagnostics.json";
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),10000);
}

async function setupCameraApp(hass, install, progress) {
  if (!hass.user?.is_admin) throw Error();
  const api = (endpoint, method="get", data={}) => hass.callWS({
    type:"supervisor/api", endpoint, method, data, timeout:endpoint.endsWith("/install") ? 3600 : 90
  });
  const installed = async () => {
    const {addons} = await api("/addons");
    return addons.find(a=>a.slug==="local_anyprinthub_camera") || addons.find(a=>a.slug===cameraApp);
  };
  let app = await installed();
  if (install && !app) {
    const {repositories} = await api("/store");
    if (!repositories.some(r=>r.slug===cameraRepo))
      await api("/store/repositories","post",{repository:cameraSource});
    const repo = await api("/store/repositories/"+cameraRepo);
    if (repo.source!==cameraSource || repo.slug!==cameraRepo) throw Error();
    progress("check");
    const item = await api("/store/addons/"+cameraApp);
    if (item.slug!==cameraApp || item.repository!==cameraRepo || !item.available || item.installed) throw Error();
    progress("install");
    // The local compiler has no progress. Only display measurements for this app.
    let active=true;
    let poll;
    const sample=async()=>{
      try {
        const {jobs}=await api("/jobs/info");
        const job=jobs.find(j=>j.reference===cameraApp && !j.done &&
          ["app_manager_install","addon_manager_install"].includes(j.name));
        if (active && Number.isFinite(job?.progress) && job.progress>0 && job.progress<=100)
          progress("install",job.progress);
      } catch { /* Older Supervisors still get the phase and elapsed time. */ }
      if (active) poll=setTimeout(sample,2000);
    };
    poll=setTimeout(sample,1200);
    try {
      await api("/store/addons/"+cameraApp+"/install","post");
    } finally {
      active=false;
      clearTimeout(poll);
    }
    app = await installed();
    if (app?.slug!==cameraApp) throw Error();
  }
  if (!app) throw Error();
  if (app.slug===cameraApp && (await api("/store/repositories/"+cameraRepo)).source!==cameraSource) throw Error();
  progress("start");
  if (app.state!=="started") await api("/addons/"+app.slug+"/start","post");
  progress("ready");
}

function showCameraProgress(box, task, tr, signal) {
  const phases = [
    ["source",tr("App-Quelle prüfen","Check app source")],
    ["check",tr("Kompatibilität prüfen","Check compatibility")],
    ["install",tr("App installieren","Install app")],
    ["start",tr("App starten","Start app")],
    ["ready",tr("Bereitschaft prüfen","Check readiness")]
  ].slice(task.install ? 0 : 3);
  box.replaceChildren();
  const head=add(box,"div");
  head.className="setupHeading";
  add(head,"b","AnyPrintHub Camera");
  const percent=add(head,"b");
  percent.hidden=true;
  const elapsed=add(head,"time");
  elapsed.setAttribute("aria-live","off");
  const bar=add(box,"progress");
  bar.setAttribute("aria-label",tr("Einrichtung läuft","Setup in progress"));
  const list=add(box,"ol");
  const rows=phases.map(([,text])=>add(list,"li",text));
  const hint=add(box,"p",tr("Das kann einige Minuten dauern. Die Kamera bleibt aus.",
    "This may take several minutes. The camera stays off."));
  let last;
  const update=()=>{
    const seconds=Math.floor((performance.now()-task.since)/1000);
    elapsed.textContent=Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0");
    percent.hidden=task.percent==null;
    if (!percent.hidden) {
      bar.max=100;
      bar.value=task.percent;
      percent.textContent=Math.floor(task.percent)+" %";
    } else bar.removeAttribute("value");
    if (last===task.step) return;
    last=task.step;
    const active=phases.findIndex(([id])=>id===task.step);
    rows.forEach((row,i)=>{
      row.className=i<active?"done":i===active?"current":"";
      if(i===active) row.setAttribute("aria-current","step");
      else row.removeAttribute("aria-current");
      row.replaceChildren(i<active?icon("yes"):String(i+1));
      add(row,"span",phases[i][1]);
    });
    hint.hidden=last!=="install" && last!=="start" && last!=="ready";
  };
  update();
  const timer=setInterval(update,1000);
  task.listeners.add(update);
  const clear=()=>{
    clearInterval(timer);
    task.listeners.delete(update);
    signal.removeEventListener("abort",clear);
  };
  signal.addEventListener("abort",clear,{once:true});
  return clear;
}
const sources = hass => Object.values(hass?.states ?? {}).filter(
  s => s.entity_id.startsWith("sensor.") && s.attributes.anyprinthub === true
);
const german = hass => (hass?.language || "en").startsWith("de");
const label = (hass, de, en) => german(hass) ? de : en;
export function printerTitle(a) {
  const name=(a.friendly_name||"").replace(/^AnyPrintHub\s+/i,"")
    .replace(/\s+(?:Druckerstatus|Printer status)$/i,"").trim();
  const parts=name.split(/\s+AnyPrintHub\s+/i);
  return (parts.length===2 && parts[0]===parts[1]?parts[0]:name) || a.device_profile?.model || "AnyPrintHub";
}


// Approximate color names aid navigation. The swatch and its tooltip retain exact RGB.
function filamentColor(rgb,tr) {
  if(!Array.isArray(rgb)||rgb.length!==3||!rgb.every(v=>Number.isInteger(v)&&v>=0&&v<=255))
    return tr("Farbe offen","Unknown color");
  const [r,g,b]=rgb, lo=Math.min(...rgb), hi=Math.max(...rgb), d=hi-lo;
  if(hi<34) return tr("Schwarz","Black");
  if(d<18 || d<hi*.1) return hi>227?tr("Weiß","White"):hi<89?tr("Dunkelgrau","Dark gray"):tr("Grau","Gray");
  const hue=((hi===r?(g-b)/d:hi===g?2+(b-r)/d:4+(r-g)/d)*60+360)%360;
  if(hue<15 || hue>=345) return lo>125?tr("Rosa","Pink"):tr("Rot","Red");
  if(hue<47) return hi<175?tr("Braun","Brown"):lo>155?tr("Beige","Beige"):tr("Orange","Orange");
  if(hue<70) return tr("Gelb","Yellow");
  if(hue<158) return tr("Grün","Green");
  if(hue<192) return tr("Türkis","Teal");
  if(hue<255) return tr("Blau","Blue");
  if(hue<295) return tr("Violett","Purple");
  return tr("Pink","Pink");
}

// Static, local line art. The adjacent text also labels each symbol for assistive technology.
// User-entered estimates are scoped to this HA user, origin and printer. No implicit prices.
export function printRates(h,entity,save) {
  const basis=h.states?.[entity]?.attributes?.device_profile?.technology==="resin"?"litre":"kg";
  const key="anyprinthub:rates:"+JSON.stringify([h.user?.id,entity,basis]);
  const valid=r=>Array.isArray(r)&&r.length===3&&r.every((v,i)=>Number.isFinite(v)&&v>=0&&v<=[10000,5000,100][i]);
  try {
    if(save===null) {localStorage.removeItem(key);return true;}
    if(save!==undefined) {
      if(!valid(save)) return false;
      localStorage.setItem(key,JSON.stringify(save));
      return true;
    }
    const rates=JSON.parse(localStorage.getItem(key));
    return valid(rates)?rates:null;
  } catch {return save===undefined?null:false;}
}
export function printCost(rates,quantity,minutes) {
  if(!rates || !Number.isFinite(quantity) || quantity<0 || !Number.isFinite(minutes) || minutes<0) return null;
  const [price,watts,tariff]=rates;
  const material=quantity*price/1000,kwh=minutes*watts/60000,energy=kwh*tariff;
  return {material,kwh,energy,total:material+energy};
}

const artwork = {
  cog: "M10 2h4l.5 2.5 2 .9 2.2-1.3 2.1 3.5-2 1.6.2 2.2 2.5 1-.9 4-2.7-.1-1.4 1.7.7 2.5-3.7 1.5-1.4-2.2H10l-1.6 2-3.6-1.9.9-2.5-1.3-1.8-2.6-.1-.5-4 2.5-.8.5-2.1-1.8-1.8 2.4-3.2 2.2 1.4 2-.7Z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
  bell: "M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3zM10 20q2 3 4 0",
  euro: "M19 5a8 9 0 1 0 0 14M3 10h12M3 14h10",
  plus:"M4 12h16M12 4v16", chevron:"m9 6 6 6-6 6",
  lock:"M5 10h14v11H5ZM8 10V7a4 4 0 0 1 8 0v3M12 14v3",
  dial:"M3 19a10 10 0 1 1 18 0ZM12 14l5-6M5 12h2m5-7v2m5 5h2",
  fan:"M14 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM10 10C2 4 12 0 14 4q2 3-2 6m2 0c7-6 10 6 5 6q-3 0-5-3m0 1c3 9-10 9-8 3q1-3 5-3m-1 0C0 18 1 5 6 8q2 1 4 4",
  back: "M20 12H4l7-7m-7 7 7 7",
  save: "M4 3h12l4 4v14H4ZM8 3v6h7V3M8 20v-6h8v6",
  down: "M12 3v17m-7-7 7 7 7-7",
  up: "M12 21V4m-7 7 7-7 7 7",
  play: "M7 4v16l13-8Z",
  stop: "M5 5h14v14H5Z",
  refill: "M3 11a9 9 0 0 1 16-5l2 3m0-5v5h-5M21 13a9 9 0 0 1-16 5l-2-3m0 5v-5h5",
  archive: "M3 4h18v5H3ZM5 9v11h14V9M10 13h4",
  expand: "M3 9V3h6M15 3h6v6M21 15v6h-6M9 21H3v-6",
  shrink: "M9 3v6H3M21 9h-6V3M15 21v-6h6M3 15h6v6",
  close: "M5 5l14 14M5 19 19 5",
  history: "M3 6v5h5M4 10a9 9 0 1 1 1 8M12 7v5l4 2",
  live: "M3 5h13v14H3zM16 10l6-3v10l-6-3",
  gantry: "M3 19V3h18v16M3 7h6m6 0h6M9 5h6v4l-3 2-3-2ZM6 17h12M2 21h20",
  enclosure: "M2 2h20v20H2zM5 6h14v13H5zM9 6v3l3 2 3-2V6M15 4h3",
  vat: "M4 17V5l2-3h12l2 3v12M3 17h18v5H3zM10 19.5h4M8 7h8M12 7v4M8 11h8",
  cube: "M12 2 3 7v10l9 5 9-5V7ZM3 7l9 5 9-5M12 12v10",
  nozzle: "M6 3h12v5H6zM8 8v4h8V8M5 12h14v4l-5 3v2h-4v-2l-5-3z",
  bed: "m3 14 9 4 9-4M3 18l9 4 9-4M7 11c-4-4 3-4 0-8m5 8c-4-4 3-4 0-8m5 8c-4-4 3-4 0-8",
  humidity: "M12 2C10 6 5 11 5 15a7 7 0 0 0 14 0C19 11 14 6 12 2ZM8 15q0 3 3 3",
  temperature: "M9 14V5a3 3 0 1 1 6 0v9a5 5 0 1 1-6 0ZM12 10v8M18 5h2m-2 4h2",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 6v6l4 2",
  reel: "M21 11a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM15 11a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM12 20h10",
  ace: "M2 8l2-4h16l2 4v11H2ZM2 9h20M6 12v4m4-4v4m4-4v4m4-4v4",
  camera: "M3 6h12v12H3zM15 10l6-3v10l-6-3",
  usb: "M8 9V2h8v7M6 9h12v9l-3 4H9l-3-4ZM11 5v1m2-1v1",
  cloud: "M7 18a5 5 0 1 1 0-10 6 6 0 0 1 11 2 4 4 0 0 1 0 8Z",
  signal: "M2 8q10-9 20 0M5 12q7-6 14 0m-11 4q4-3 8 0M12 20h.1",
  info: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM11 11h1v6m-2 0h4M12 7v.2",
  pulse: "M2 12h5l3-9 4 18 3-9h5",
  arrow: "m6 9 6 6 6-6",
  yes: "m4 12 5 5L20 6",
  no: "M5 12h14",
  unknown: "M8 8a4 4 0 1 1 6 3.5q-2 1-2 3M12 19v.2",
  plug: "M8 3v5m8-5v5M5 8h14v4a7 7 0 0 1-14 0ZM12 19v3",
  light: "M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9ZM10 21h4",
  level: "M3 19h18M3 5v9h18V5M7 9h10M12 5v4",
  files: "M2 5h8l2 3h10v12H2Z",
  upload: "M12 16V3M6 9l6-6 6 6M3 15v5h18v-5",
  trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
  grid:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  chart:"M3 3v18h18M8 16v-5m5 5V5m5 11V8",
  printer:"M5 8V3h14v5M5 18H3V8h18v10h-2M6 14h12v7H6zM17 11h1",
  color: "M12 10a4 4 0 1 1 0-8 4 4 0 0 1 0 8ZM10 16a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM22 16a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z"
};
function icon(key) {
  const create = tag => document.createElementNS("http://www.w3.org/2000/svg", tag);
  const svg = create("svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.classList.add(key);
  const line = create("path");
  line.setAttribute("d", artwork[key]);
  svg.append(line);
  if (["gantry","enclosure","vat"].includes(key)) {
    const fill = create("path");
    fill.setAttribute("d", key === "vat" ? "M6 13h12v3H6Z" : "M8 16v-2l4-2 4 2v2Z");
    fill.setAttribute("fill", "currentColor");
    svg.append(fill);
  }
  return svg;
}

const add = (parent, element, text = "") => {
  const node = document.createElement(element);
  node.textContent = text;
  parent.append(node);
  return node;
};
const iconButton = (parent, key, title, click) => {
  const button = add(parent,"button");
  button.type = "button";
  button.className = key;
  button.setAttribute("aria-label", title);
  button.title = title;
  button.append(icon(key));
  button.onclick = click;
  return button;
};
const cameraAvailable = (hass, id) => /^camera\.[a-z0-9_]+$/.test(id) &&
  !!hass.states[id] && !["unknown","unavailable"].includes(hass.states[id].state);

// Model illustrations are drawn locally. Only known chassis and observed accessories are pictured.
const models = {
  "Photon M3 Premium":"resin","Photon Mono M5":"resin","Photon Mono M5s Pro":"resin",
  "Photon Mono M7":"resin","Photon Mono M7 Max":"resin","Photon P1":"resin","Photon P1 Max":"resin",
  "Kobra 2 Plus":"large",
  "Kobra 2": "mini", "Kobra 2 Pro": "pro", "Kobra 2 Max": "max",
  "Kobra 3": "three", "Kobra 3 Max": "large", "Kobra 3 Combo": "combo",
  "Kobra 3 Combo V2": "v2", "Kobra 3 V2": "v2", "Kobra X": "x",
  "Kobra S1": "s1", "Kobra S1 Max": "s1max", "Photon Mono M5s": "m5", "Photon Mono M7 Pro": "m7"
};
const hardwareNames = {
  nozzle_selection:["Düse","Nozzle"], build_plate_selection:["Druckplatte","Build plate"],
  camera_light:["Kameralicht","Camera light"], printhead_light:["Druckkopflicht","Printhead light"],
  box_light:["Gehäuselicht","Enclosure light"],
  target_nozzle_temp:["Düsensollwert","Nozzle target"],target_hotbed_temp:["Bettsollwert","Bed target"],
  fan_speed_pct:["Bauteillüfter","Part fan"],aux_fan_speed_pct:["Zusatzlüfter","Auxiliary fan"],
  box_fan_level:["Gehäuselüfter","Chamber fan"],print_speed_mode:["Geschwindigkeit","Speed"]
};
const threadPaint=(colors,kind=1)=>{
  if(colors[0][3]===0) return "repeating-conic-gradient(#c6cbd3 0 25%, #f8fafc 0 50%) 0 0/14px 14px";
  const rgb=colors.map(c=>"rgb("+c.slice(0,3).join(",")+")");
  if(kind===3 && rgb.length===2)return "linear-gradient(90deg,"+rgb[0]+" 50%,"+rgb[1]+" 50%)";
  return rgb.length===1?rgb[0]:"linear-gradient("+(kind===2?"90deg":"0deg")+","+rgb.join(",")+")";
};
const plates = {textured_pei_plate:["Strukturierte PEI-Platte","Textured PEI plate"],
  smooth_transfer_plate:["Glatte Transferplatte","Smooth transfer plate"],
  low_temperature_plate:["Niedrigtemperaturplatte","Low temperature plate"]};
const hardwareLabel = (key,value,item,tr) => {
  if (value == null && item.last != null && item.reported_at) {
    const stamp = new Date(item.reported_at);
    const time = stamp.toLocaleTimeString(tr("de","en"),{hour:"2-digit",minute:"2-digit"});
    return tr("Zuletzt ","Last ")+(item.last ? tr("Ein","On") : tr("Aus","Off"))+" · "+time;
  }
  if (value == null) return tr("Status unbekannt","State unknown");
  if (key === "nozzle_selection") {
    const [metal,size] = value.split("_");
    const mm = size.slice(0,1)+tr(",",".")+size.slice(1)+" mm";
    return (metal === "steel" ? tr("Gehärteter Stahl","Hardened steel") : tr("Messing","Brass"))+" · "+mm;
  }
  if (key === "build_plate_selection") return tr(...plates[value]);
  if (key.endsWith("_light")) return value ? tr("Ein","On") : tr("Aus","Off");
  if (key === "print_speed_mode") {
    const text = item.options[value];
    return text === String(value) ? tr("Modus ","Mode ")+value : text+" · "+value;
  }
  if (key === "box_fan_level") return tr("Stufe ","Level ")+value;
  return value + (key.endsWith("_temp") ? " °C" : " %");
};

function hardwareIcon(key,value) {
  if (key.endsWith("_temp")) return icon("temperature");
  if (key === "print_speed_mode") return icon("dial");
  if (!key.endsWith("_selection") && !key.endsWith("_light")) return icon("fan");
  const part = document.createElement("span");
  part.setAttribute("aria-hidden","true");
  part.className = "part";
  if (key.endsWith("_light")) {
    part.classList.add("lamp",value === true ? "lit" : "unlit");
  } else if (key === "nozzle_selection") {
    part.classList.add(value.startsWith("brass") ? "brass" : "steel");
  } else if (Object.hasOwn(plates,value)) part.classList.add(value);
  return part;
}

function printerArt(device, fallback=false) {
  if (!device || device.conflict || !Object.hasOwn(models, device.model)) return icon("cube");
  const kind = models[device.model];
  const resin = device.technology === "resin";
  const enclosed = ["s1","s1max"].includes(kind);
  const large = ["max","large","s1max"].includes(kind);
  const svg = icon(resin ? "vat" : enclosed ? "enclosure" : "gantry");
  svg.replaceChildren();
  svg.setAttribute("viewBox", "0 0 160 128");
  svg.classList.add("machine");
  const product = {"Kobra 3":"kobra-3", "Kobra 3 Combo":"kobra-3", "Kobra X":"kobra-x"}[device.model];
  if (product && !fallback) {
    const photo = document.createElementNS(svg.namespaceURI,"image");
    photo.setAttribute("width","160");
    photo.setAttribute("height","128");
    photo.addEventListener("error",()=>svg.replaceChildren(...printerArt(device,true).childNodes),{once:true});
    photo.setAttribute("href","/anyprinthub-static/"+product+".webp");
    svg.append(photo);
    return svg;
  }
  const dark = "#192b40", edge = "#405572", silver = "#aec4d5", face = "#e2edf4";
  const accent = resin ? "#ffb339" : ["pro","max","mini"].includes(kind) ? "#49a9ff" : "#20cfbc";
  const path = (d, fill, opacity = 1) => {
    const node = document.createElementNS(svg.namespaceURI, "path");
    node.setAttribute("d", d);
    node.setAttribute("fill", fill);
    node.setAttribute("opacity", opacity);
    svg.append(node);
  };
  path("M8 109Q56 93 152 94L105 126Z",dark,.16);
  if (resin || enclosed) {
    path("M28 18 98 25V118L28 108Z",resin ? "#c6741a" : silver);
    path("M98 25 134 14V104L98 118Z",resin ? "#945027" : edge);
    path("M28 18 65 7 134 14 98 25Z",resin ? "#ffd46a" : face);
    path("M35 26 91 32V96L35 89Z",dark);
    path("M43 32 84 36V79L43 75Z",edge);
    path("M40 77 57 70 87 74 75 82Z",silver);
    if (resin) {
      path("M60 31h6v27L60 57ZM44 54 83 58V64L44 60Z",face);
      path("M28 18 98 25V93L28 84Z",accent,.72);
      path("M28 84 98 93V118L28 108Z",edge);
      path("M98 93 134 80V104L98 118Z",dark);
      if (kind === "m7") path("M114 49 132 43V78L114 84Z",dark);
    } else {
      path("M42 46 86 50V54L42 50ZM57 41 72 43V57L64 63 57 56Z",silver);
      path("M60 49h9v5h-9ZM104 34 128 26V90L104 100Z",dark);
      path("M93 50h4v14h-4Z",accent);
    }
    path("M39 28 79 32 36 78V46Z",face,.18);
    path("M54 95 76 98V111L54 108Z",dark);
    path("M58 98 72 100V106L58 104Z",accent);
    if (large) path("M29 20 99 27V30L29 23Z",accent);
  } else {
    path("M20 88 60 75 143 84 96 103Z",edge);
    path("M20 88 96 99V115L20 104ZM96 99 143 84V99L96 115Z",dark);
    path("M20 88 96 99V111L20 100Z",silver);
    path("M28 88V13L36 10 126 19V88L118 91V27L38 19V88Z",dark);
    path("M28 13 118 22V29L28 20ZM28 20 35 21V88H28ZM111 27 118 28V92H111Z",edge);
    path("M30 22h2v60h-2ZM113 31h2v55h-2Z",silver);
    if (large) path("M29 20 16 92H20L34 20ZM114 29 99 97H104L118 29Z",edge);
    path("M18 82 66 66 133 74 87 93Z",silver);
    path("M22 82 67 68 128 75 87 90Z",edge);
    path("M18 82 87 93 133 74V78L87 97 18 86Z",dark);
    path("M54 80 54 70 70 64 84 67V78L68 83Z",accent);
    path("M54 70 68 73 84 67 70 64Z",face,.65);
    path("M68 73V83L84 78V67Z",dark,.23);
    path("M25 42 122 53V60L25 49ZM57 38 80 40V60L68 66 57 58Z",dark);
    path("M56 39 74 41V58L56 56Z",face);
    path("M60 44 70 45V54L60 53Z",edge);
    path("M25 96 55 100V103L25 99ZM55 37 75 39V42L55 40Z",accent);
    path("M106 92 125 86 135 97 113 105Z",edge);
    path("M111 93 124 89 130 96 115 101Z",accent);
    if (kind === "x") {
      for (let n=0; n<4; n++) path("M"+(48+n*12)+" "+(8+n)+"l8 1v10l-8-1Z", [accent,"#fe8769",silver,"#9086eb"][n]);
    } else if (["mini","pro","max"].includes(kind)) {
      path("M5 46 22 42V74L5 78Q-2 64 5 46Z",edge);
      path("M7 50 19 47V70L7 73Z",accent);
    } else if (kind === "v2") path("M29 13 118 22V25L29 16Z",accent);
  }
  if (!resin && device.ace === true) {
    path("M3 76 16 70 64 76V106L51 114 3 107Z",dark);
    path("M3 76 51 82V114L3 107Z",face);
    path("M51 82 64 76V106L51 114Z",edge);
    for (let n=0; n<4; n++) path("M"+(7+n*11)+" "+(81+n)+"l7 1v17l-7-1Z",
      ["#1ebfa9","#f19840","#ed7269","#7093db"][n]);
  }
  return svg;
}

class AnyPrintHubEditor extends HTMLElement {
  setConfig(config) { this.config = config; this.draw(); }
  set hass(value) { this.source = value; this.draw(); }

  draw() {
    if (!this.config || !this.source) return;
    const items = sources(this.source);
    const cameras = Object.values(this.source.states).filter(item => item.entity_id?.startsWith("camera."));
    const signature = JSON.stringify([this.source.language, this.config.entity, this.config.camera,
      cameras.map(item => [item.entity_id,item.attributes.friendly_name]),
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
      if (this.config.entity !== input.value) {
        this.config = { ...this.config, entity: input.value };
        delete this.config.camera;
      }
      this.draw();
      this.dispatchEvent(new CustomEvent("config-changed", {
        detail: { config: this.config }, bubbles: true, composed: true
      }));
    };
    caption.append(input);
    this.replaceChildren(caption);
    if (!cameras.length && !this.config.camera) return;
    const field = add(this, "label", label(this.source, "Kamera für Livebild (optional)", "Camera for live view (optional)"));
    const camera = add(field, "select");
    camera.style.cssText = input.style.cssText;
    camera.add(new Option(label(this.source,"Keine Kamera","No camera"), ""));
    for (const item of cameras) camera.add(new Option(item.attributes.friendly_name || item.entity_id, item.entity_id));
    if (this.config.camera && !cameras.some(item => item.entity_id === this.config.camera))
      camera.add(new Option(label(this.source,"Nicht verfügbar","Unavailable"), this.config.camera));
    camera.value = this.config.camera || "";
    camera.disabled = !input.value;
    camera.onchange = () => {
      this.config = {...this.config};
      if (camera.value) this.config.camera = camera.value;
      else delete this.config.camera;
      this.dispatchEvent(new CustomEvent("config-changed", {
        detail: { config: this.config }, bubbles:true, composed:true
      }));
    };
  }
}

// The printer reports layers, not a live XYZ position. Interpolate only inside
// the last confirmed layer (or a single percentage interval), then wait.
function printCursor(data, meta, tr) {
  const count=data.length/6, tags=meta?.tags ? atob(meta.tags) : "";
  const layers=new Uint16Array(count), tools=new Uint8Array(count);
  const lengths=new Float64Array(count+1);
  let z=-Infinity, n=0;
  if (tags && tags.length!==count*3) throw Error();
  for(let i=0;i<count;i++){
    const k=6*i;
    if(tags) {
      n=tags.charCodeAt(3*i)+256*tags.charCodeAt(3*i+1);
      if(!n || n>meta.layers || (i && n<layers[i-1])) throw Error();
      tools[i]=tags.charCodeAt(3*i+2);
    } else if(data[k+5]>z+.005) {
      z=data[k+5]; n++;
    }
    layers[i]=n;
    lengths[i+1]=lengths[i]+Math.hypot(data[k+3]-data[k],data[k+4]-data[k+1],data[k+5]-data[k+2]);
  }
  const total=tags?meta.layers:n;
  if(!Number.isInteger(total) || total<n || total>65535) throw Error();
  const colors=new Map();
  for(const tool of new Set(tools)){
    const c=meta?.colors?.[tool];
    if(Array.isArray(c) && c.length===3 && c.every(x=>Number.isInteger(x)&&x>=0&&x<=255)) colors.set(tool,c);
  }
  function boundary(table, target) {
    let l=0,r=count;
    while(l<r){
      const m=(l+r)>>1;
      if(table[m]<target) l=m+1; else r=m;
    }
    return l;
  }
  let elapsed=0, duration=30000, previous=0, key="", lastLayerAt, lastLayer;
  const cursor={tools,colors,start:0,end:0,running:false,done:false,
    update(a){
      const layer=a.job_current_layer, reported=a.job_total_layers, p=a.progress;
      const pct=Number.isFinite(p) && p>=0 && p<=100;
      const valid=Number.isInteger(layer) && layer>0 && layer<=total &&
        (!reported || reported===total);
      const phase=a.job_phase || a.job_state;
      const done=a.job_state==="finished";
      const printing=a.job_state==="printing" && phase==="printing";
      const prep=["preheating","leveling","downloading","checking","slicing"].includes(a.job_state);
      let start=0,end=0, estimate=false, label="", next="", ms=30000;
      const now=performance.now();
      if(done) {
        start=end=count; next="done";
      } else if(!prep && valid) {
        start=boundary(layers,layer);
        end=boundary(layers,layer+1);
        estimate=!tags || meta.inferred;
        next="L"+layer;
        label=tr("Schicht ","Layer ")+layer+" / "+total;
        if(lastLayer!==layer) {
          if(lastLayer+1===layer && lastLayerAt) ms=now-lastLayerAt;
          else if(a.job_time_remaining>0) ms=a.job_time_remaining*60000/(total-layer+1);
          lastLayerAt=now; lastLayer=layer;
        }
      } else if(a.job_state==="paused" && key.startsWith("L")) {
        start=cursor.start; end=cursor.end; next=key; label=cursor.label; estimate=cursor.estimate;
      } else if(!prep && pct) {
        start=Math.floor(count*p/100);
        end=Math.min(count,Math.floor(count*(p+1)/100));
        next="P"+p; estimate=true;
        if(a.job_time_remaining>0) ms=a.job_time_remaining*60000/Math.max(1,100-p);
      } else if(!prep && !pct && key && !cursor.done) {
        // Partial telemetry or a pause without counters must not rewind the model.
        start=cursor.start; end=cursor.end; next=key; label=cursor.label; estimate=cursor.estimate;
      }
      const running=printing && start<end && (valid || pct);
      if(key!==next){
        elapsed=0; duration=Math.max(3000,Math.min(180000,ms)); key=next;
      }
      if(!running || !cursor.running) previous=0;
      const status=jobLabels(tr)[a.job_state==="paused"?"paused":phase] || tr("Vorschau","Preview");
      const percent=done?100:pct?p:null;
      const text=[status,label,percent!==null?percent+" %":"",estimate?tr("geschätzt","estimated"):""].filter(Boolean).join(" · ");
      const changed=cursor.text!==text || cursor.running!==running || cursor.start!==start || cursor.end!==end;
      Object.assign(cursor,{start,end,running,done,text,label,estimate,percent});
      return changed;
    },
    advance(now, motion){
      if(!motion || !cursor.running) previous=0;
      else {
        if(previous) elapsed+=Math.min(150,now-previous);
        previous=now;
      }
      const {start,end}=cursor;
      const distance=lengths[start]+(lengths[end]-lengths[start])*Math.min(1,elapsed/duration);
      const i=Math.max(start,Math.min(end-1,boundary(lengths,distance)-1));
      const t=(distance-lengths[i])/(lengths[i+1]-lengths[i] || 1);
      return {i,t,more:motion && cursor.running && elapsed<duration};
    }
  };
  return cursor;
}

// Orthographic projection of sampled extrusion paths. No macros or printer instructions.
function paths3D(parent, encoded, tr, live=null) {
  const bytes = Uint8Array.from(atob(encoded), c=>c.charCodeAt(0));
  if (!bytes.length || bytes.length%24 || bytes.length>32000*24) throw Error();
  const data = new Float32Array(bytes.buffer);
  const lo = [Infinity,Infinity,Infinity], hi = lo.map(x=>-x);
  data.forEach((v,i)=>{
    if (!Number.isFinite(v) || Math.abs(v)>8192) throw Error();
    lo[i%3]=Math.min(lo[i%3],v);
    hi[i%3]=Math.max(hi[i%3],v);
  });
  const mid = lo.map((v,i)=>(v+hi[i])/2);
  const span = lo.map((v,i)=>hi[i]-v);
  const size = Math.max(1,Math.hypot(...span));
  const canvas = add(parent,"canvas");
  canvas.className = "pathView";
  canvas.tabIndex = 0;
  canvas.setAttribute("aria-label",tr("3D-Druckvorschau. Ziehen oder Pfeiltasten zum Drehen, Doppelklick zum Zurücksetzen.",
    "3D print preview. Drag or use arrow keys to rotate, double-click to reset."));
  const ctx=canvas.getContext("2d");
  // Composite moving details over a cached projection. A frame draws just
  // the new trace, even on a large file with thousands of completed lines.
  const cursor=live && printCursor(data,live.animation,tr);
  const scene=document.createElement("canvas"), base=scene.getContext("2d");
  let yaw=.62, tilt=.5, zoom=1, drag, frame, lastPaint=0, dirty=true, drawn=0, project, width, density;
  let motion=!matchMedia("(prefers-reduced-motion: reduce)").matches, visible=true;
  const shade=(i,depth=0)=>{
    const color=cursor?.colors.get(cursor.tools[i]);
    if(!color) return "hsl("+(186-12*depth)+" 70% "+(56+20*depth)+"%)";
    return "rgb("+color.map(x=>Math.round(x*(.86+.14*depth)+Math.max(0,30-x)*(.9+.5*depth))).join(",")+")";
  };
  function trace(c,i,t=1) {
    const k=6*i, a=project(data[k],data[k+1],data[k+2]), b=project(data[k+3],data[k+4],data[k+5]);
    const tip=[a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1])];
    c.moveTo(...a); c.lineTo(...tip);
    return tip;
  }
  function build() {
    density=Math.min(2,window.devicePixelRatio || 1,1800/Math.max(1,canvas.clientWidth));
    const w=scene.width=canvas.width=Math.round(canvas.clientWidth*density);
    const h=scene.height=canvas.height=Math.round(canvas.clientHeight*density);
    if(!w || !h) return;
    const scale=zoom*Math.min(w*.92,h*.97)/size;
    const cx=Math.cos(yaw), sx=Math.sin(yaw), cy=Math.cos(tilt), sy=Math.sin(tilt);
    project=(x,y,z)=>[w/2+((x-mid[0])*cx-(y-mid[1])*sx)*scale,
      h*.53+(((x-mid[0])*sx+(y-mid[1])*cx)*sy-(z-mid[2])*cy)*scale];
    const bed=(x,y)=>project(mid[0]+x*size,mid[1]+y*size,lo[2]);
    base.lineWidth=density*.75;
    base.strokeStyle="#84bdd463"; base.fillStyle="#203649";
    base.beginPath();
    for(const [x,y] of [[-.5,-.5],[.5,-.5],[.5,.5],[-.5,.5]]) base.lineTo(...bed(x,y));
    base.closePath(); base.fill(); base.stroke();
    base.strokeStyle="#88b9d52b"; base.beginPath();
    for(let i=-4;i<=4;i++){
      base.moveTo(...bed(i/10,-.5)); base.lineTo(...bed(i/10,.5));
      base.moveTo(...bed(-.5,i/10)); base.lineTo(...bed(.5,i/10));
    }
    base.stroke();
    const bands=new Map(), ghost=new Path2D();
    drawn=cursor?cursor.start:data.length/6;
    for(let i=0;i<data.length/6;i++){
      if(i>=drawn){trace(ghost,i);continue;}
      const k=6*i;
      const depth=((data[k]-mid[0])*sx+(data[k+1]-mid[1])*cx)*cy+(data[k+2]-mid[2])*sy;
      const bin=Math.round(depth*28/size), id=bin*256+(cursor?.tools[i]||0);
      if(!bands.has(id)) bands.set(id,{path:new Path2D(),color:shade(i,bin/14)});
      trace(bands.get(id).path,i);
    }
    width=Math.max(1.35*density,Math.min(3*density,.55*scale));
    base.strokeStyle="#bbe7ff38"; base.lineWidth=density; base.stroke(ghost);
    base.lineCap="round"; base.lineWidth=width;
    for(const key of [...bands.keys()].sort((a,b)=>a-b)){
      const {path,color}=bands.get(key);
      base.strokeStyle=color; base.stroke(path);
    }
    dirty=false;
  }
  function paint(now) {
    frame=null;
    if(!visible) return;
    if(!dirty && now-lastPaint<40){frame=requestAnimationFrame(paint);return;}
    lastPaint=now;
    if(dirty) build();
    if(dirty) return;
    const moving=cursor && cursor.end>cursor.start;
    const pos=moving && cursor.advance(now,motion);
    if(moving){
      base.lineWidth=width*1.35;
      while(drawn<pos.i){
        base.beginPath(); base.strokeStyle=shade(drawn,1);
        trace(base,drawn++); base.stroke();
      }
    }
    ctx.clearRect(0,0,canvas.width,canvas.height);
    ctx.drawImage(scene,0,0);
    if(!moving) return;
    ctx.save();
    ctx.strokeStyle=shade(pos.i,1); ctx.lineWidth=width*1.6; ctx.lineCap="round";
    ctx.shadowColor="#66fff1"; ctx.shadowBlur=6*density;
    ctx.beginPath();
    const [x,y]=trace(ctx,pos.i,pos.t);
    ctx.stroke();
    ctx.translate(x,y); ctx.scale(density,density);
    ctx.beginPath();ctx.arc(0,0,3.2,0,Math.PI*2);ctx.fillStyle="#fff6bb";ctx.fill();
    ctx.shadowBlur=0;
    const metal=ctx.createLinearGradient(-9,0,9,0);
    metal.addColorStop(0,"#6b3b0d"); metal.addColorStop(.38,"#ffdf95"); metal.addColorStop(1,"#b86418");
    ctx.fillStyle=metal;ctx.beginPath();
    ctx.moveTo(-7,-12);ctx.lineTo(-1,-2);ctx.lineTo(1,-2);ctx.lineTo(7,-12);ctx.fill();
    ctx.fillRect(-9,-17,18,6);ctx.fillStyle="#a5bfce";ctx.fillRect(-6,-23,12,6);
    ctx.fillStyle="#354e65";ctx.fillRect(-11,-28,22,6);
    ctx.fillStyle=shade(pos.i,1);ctx.fillRect(-9,-26,18,2);
    ctx.restore();
    if(pos.more) frame=requestAnimationFrame(paint);
  }
  const render=()=>{
    tilt=Math.max(.08,Math.min(1.5,tilt));
    zoom=Math.max(.6,Math.min(3,zoom));
    dirty=true;
    if(!frame && visible) frame=requestAnimationFrame(paint);
  };
  canvas.onpointerdown=e=>{
    canvas.setPointerCapture(e.pointerId);
    drag=[e.clientX,e.clientY,yaw,tilt];
  };
  canvas.onlostpointercapture=()=>{drag=null;};
  canvas.onpointermove=e=>{
    if(!drag) return;
    yaw=drag[2]+(e.clientX-drag[0])*.012;
    tilt=drag[3]+(e.clientY-drag[1])*.012;
    render();
  };
  canvas.onwheel=e=>{
    if(live && !e.ctrlKey && !e.shiftKey) return;
    e.preventDefault();zoom*=e.deltaY<0?1.12:.89;render();
  };
  canvas.ondblclick=()=>{yaw=.62;tilt=.5;zoom=1;render();};
  canvas.onkeydown=e=>{
    if(!["ArrowUp","ArrowDown","ArrowLeft","ArrowRight","+","-","Home"].includes(e.key))return;
    e.preventDefault();
    if(e.key==="Home") return canvas.ondblclick();
    yaw+=e.key==="ArrowLeft"?-.15:e.key==="ArrowRight"?.15:0;
    tilt+=e.key==="ArrowUp"?-.12:e.key==="ArrowDown"?.12:0;
    zoom*=e.key==="+"?1.12:e.key==="-"?.89:1;
    render();
  };
  const observer=new ResizeObserver(render);
  observer.observe(canvas);
  const viewport=new IntersectionObserver(([entry])=>{
    visible=entry.isIntersecting;
    if(visible) render();
  });
  viewport.observe(canvas);
  let tools, readout;
  const dispose=()=>{
    observer.disconnect(); viewport.disconnect(); cancelAnimationFrame(frame);
    canvas.remove(); tools?.remove(); readout?.remove();
    scene.width=scene.height=0;
  };
  if(live){
    tools=add(parent,"div"); tools.className="pathTools";
    function tool(text,label,click) {
      const button=add(tools,"button",text);
      button.type="button"; button.ariaLabel=button.title=label; button.onclick=click;
      return button;
    }
    tool("+",tr("Vergrößern","Zoom in"),()=>{zoom*=1.24;render();});
    tool("−",tr("Verkleinern","Zoom out"),()=>{zoom/=1.24;render();});
    tool("↺",tr("Ansicht zurücksetzen","Reset view"),canvas.ondblclick);
    readout=add(parent,"div"); readout.className="pathInfo";
    const text=add(readout,"b"), bar=add(readout,"progress");
    bar.max=100;
    bar.ariaLabel=tr("Druckfortschritt","Print progress");
    const toggle=tool("",tr("Nur die Animation anhalten oder fortsetzen","Pause or resume the animation only"),()=>{
      motion=!motion; sync();render();
    });
    function sync(){
      toggle.setAttribute("aria-pressed",String(motion));
      toggle.textContent=motion?"Ⅱ":"▶";
    }
    sync();
    dispose.update=a=>{
      if(!cursor.update(a)) return;
      text.textContent=cursor.text;
      bar.hidden=cursor.percent===null;
      bar.value=cursor.percent??0;
      live.caption.textContent=cursor.done?tr("✓ Fertig","✓ Finished"):tr("3D · Simulation","3D · Simulation");
      live.caption.classList.toggle("complete",cursor.done);
      toggle.hidden=!cursor.running;
      render();
    };
    dispose.update(live.attributes);
  }
  render();
  return dispose;
}

const jobLabels = tr => ({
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
});

class AnyPrintHubCard extends HTMLElement {
  disconnectedCallback() {
    this.dismiss();
  }

  assistantSection(card,a,tr,opened) {
    const w=a.workbench || {}, flags=w.assist || {};
    const names={
      break:["Filamentbruch","Filament break"],jam:["Filamentstau","Filament jam"],
      remaining:["Restmenge","Remaining material"],belt:["Riemen","Belt"],
      lost_step:["Schrittverlust","Lost steps"],
      ai:["KI-Erkennung","AI detection"],photo:["Abschlussfoto","Completion photo"]
    };
    const settings=Object.keys(names).filter(k=>typeof flags[k]==="boolean");
    const devices=Object.entries(w.firmware || {});
    if (!settings.length && !devices.length && !w.queue && !w.ai_available && !w.assist_available && !Number.isInteger(w.flush)) return;
    const panel=add(card,"details");
    panel.className="guide";
    panel.open=opened;
    const head=add(panel,"summary");
    head.append(icon("level"),tr("Druckassistent","Print assistant"));
    const pending=devices.filter(([,d])=>d.needed || ["install","download","failed"].includes(d.stage));
    add(head,"small",pending.length ? pending.length+" × Firmware" :
      settings.length ? settings.filter(k=>flags[k]).length+" / "+settings.length+tr(" aktiv"," enabled") : devices.length ? "Firmware" : "");
    head.append(icon("down"));
    if (settings.length) {
      add(panel,"h4",tr("Geräteeinstellungen","Device settings"));
      const list=add(panel,"div");
      list.className="guideFlags";
      for (const key of settings) {
        const line=add(list,"div");
        line.append(icon(flags[key]?"yes":"close"),tr(...names[key]));
        add(line,"b",flags[key]?tr("An","On"):tr("Aus","Off"));
        if (flags[key]) line.className="enabled";
      }
    }
    const tools=add(panel,"div");
    tools.className="prefTools";
    for (const [group,available,symbol,title] of [
      ["assist",w.assist_available,"level",tr("Schutzfunktionen","Safeguards")],
      ["ai",w.ai_available,"pulse",tr("KI-Status abfragen","Query AI status")],
      ["flush",Number.isInteger(w.flush),"color",tr("Spülmenge","Flush volume")+" · "+w.flush],
      ["queue",w.queue,"files",tr("Warteschlange","Print queue")]
    ]) {
      if (!available || !this.source.user?.is_admin) continue;
      const button=add(tools,"button");
      button.className="pref-"+group;
      button.append(icon(symbol),title,icon("arrow"));
      button.onclick=()=>this.preferenceDialog(group,title,names,tr);
    }
    if (w.ai_available && this.source.user?.is_admin)
      add(panel,"small",tr("Liest die KI-Einstellungen am Drucker aus. Kein Kamerastart.",
        "Reads AI settings from the printer. The camera stays closed."));
    if (Number.isInteger(w.flush) && !this.source.user?.is_admin)
      add(panel,"p",tr("Spülmenge","Flush volume")+" · "+w.flush);
    const stages={install:["Installation","Installing"],download:["Download","Downloading"],
      done:["Abgeschlossen","Completed"],failed:["Fehlgeschlagen","Failed"]};
    const updating=devices.some(([,d])=>["download","install"].includes(d.stage));
    if (devices.length) {
      add(panel,"h4","Firmware");
      const note=!updating && devices.some(([,d])=>d.stage==="failed") ?
        tr("Update fehlgeschlagen. Prüfe den Hinweis am Gerät.","Update failed. Check the device.") :
        !updating && w.firmware_restored ? tr("Nach HA-Neustart · Warte auf die Zielversion. Kein erneuter Auftrag.",
          "After HA restart · Waiting for the target version. No retry.") :
        !updating && w.firmware_result==="unconfirmed" ? tr("Zielversion nicht bestätigt. Bitte am Gerät prüfen.",
          "Target version unconfirmed. Check the device.") :
        !updating && w.firmware_result==="verified" && !pending.length ? tr("Zielversion bestätigt.","Target version verified.") :
        w.firmware_pending&&!updating?tr("Update angefordert. Prüfe den Stand am Gerät. Weitere Aufträge sind vorerst gesperrt.",
        "Update requested. Check the device. Further submissions are temporarily blocked."):updating ? tr("Update läuft. Stromversorgung und Verbindung aufrechterhalten.","Updating. Keep power and network connected.") :
        devices.some(([,d])=>d.stage==="failed") ? tr("Update fehlgeschlagen. Prüfe den Hinweis am Gerät.","Update failed. Check the device.") :
        devices.some(([,d])=>d.needed) ? tr("Vor dem Update Druck und Trocknung beenden. Prüfe vor der Installation das Zielgerät und die Stromversorgung.",
          "Finish printing and drying first. Check the target device and power supply before installing.") :
        tr("Vom Gerät gemeldete Versionen. Bei einer neuen Version erscheint hier die Updateprüfung.","Versions reported by the device. When a new version is available, review it here.");
      add(panel,"small",note);
      if(!updating && devices.some(([,d])=>d.needed)) {
        const busy=a.work_state==="busy" || a.dry_status_is_drying || a.secondary_dry_status_is_drying;
        const state=busy?tr("Warten · Drucker oder ACE aktiv","Wait · Printer or ACE busy"):
          a.work_state==="free"?tr("Drucker im Leerlauf · ACE und Stromversorgung prüfen","Printer idle · Check ACE and power"):
          tr("Betriebszustand am Gerät prüfen","Check device status");
        const line=add(panel,"p",state);
        line.prepend(icon(busy?"clock":"info"));
      }
    }
    for (const [k,d] of devices) {
      const row=add(panel,"div");
      row.className="fwRow";
      row.append(icon(k==="printer"?"gantry":"ace"));
      const unit=k==="printer"?tr("Drucker","Printer"):k==="ace0"?"ACE 1":"ACE 2";
      const part=add(row,"div");
      add(part,"b",unit);
      add(part,"small",(d.current || "–")+(d.target?" → "+d.target:""));
      const state=Object.hasOwn(stages,d.stage)?tr(...stages[d.stage]):
        d.needed?tr("Verfügbar","Available"):d.needed===false?tr("Aktuell","Up to date"):"–";
      add(row,"span",state+(Number.isFinite(d.progress)?" · "+d.progress+" %":""));
      if (!updating && d.needed && d.current && d.target && this.source.user?.is_admin &&
          ["printer","ace0","ace1"].includes(k) && !a.device_profile?.observation_only) {
        const check=add(row,"button",tr("Update prüfen","Review update"));
        check.className="reviewFirmware";
        check.dataset.unit=k;
        check.disabled=!!w.firmware_pending || a.work_state!=="free" || !a.mqtt_ready || a.cloud_status!=="connected" ||
          a.dry_status_is_drying===true || a.secondary_dry_status_is_drying===true;
        check.onclick=()=>this.firmwareDialog(k,unit,d,tr);
      }
      if (Number.isFinite(d.progress)) {
        const bar=add(row,"progress");
        bar.max=100; bar.value=d.progress;
        bar.setAttribute("aria-label",unit+" · "+state);
      }
    }
  }

  async firmwareDialog(unit,name,expected,tr) {
    const entity_id=this.config.entity;
    const body=this.openView("firmware","Firmware · "+name,tr), modal=this.modal;
    body.classList.add("prefBody","updateReview");
    modal.origin=".reviewFirmware[data-unit="+unit+"]";
    const call=(action,args={})=>this.source.callWS({type:"anyprinthub/assistant",entity_id,action,unit,...args});
    const message=text=>{body.replaceChildren();add(body,"p",text).role="status";};
    const valid=()=>this.modal===modal && this.source.user?.is_admin && this.config.entity===entity_id;
    const state=()=>this.source.states[entity_id];
    const idle=()=>valid() && state()?.state==="online" && state()?.attributes.work_state==="free" &&
      state().attributes.workbench?.firmware?.[unit]?.target===expected.target;
    message(tr("Freigabe wird geprüft …","Checking eligibility …"));
    let review;
    try{
      review=await call("firmware_review");
      if(!idle() || review.current!==expected.current || review.target!==expected.target || review.unit!==unit ||
          !review.revision)throw Error();
    }catch{
      if(valid()) message(tr("Update gesperrt. Prüfe Slicer-Anmeldung, MQTT, Leerlauf, ACE und die gemeldeten Versionen. Bei unklaren Angaben nutze die Hersteller-App.",
        "Update locked. Check slicer sign-in, MQTT, idle state, ACE and reported versions. Use the vendor app if data is incomplete."));
      return;
    }
    body.replaceChildren();
    add(body,"b",printerTitle(state().attributes)+" · "+name);
    add(body,"h3",review.current+" → "+review.target);
    add(body,"small",tr("Freigabe für 60 Sekunden · nur dieses Gerät","Valid for 60 seconds · this device only"));
    add(body,"p",tr("Der Hersteller bestimmt die angebotene Version. Das Gerät kann neu starten. Während des Updates weder ausschalten noch den Stecker ziehen.",
      "The vendor selects the offered version. The device may restart. Keep power connected throughout the update."));
    const row=add(body,"label"), ack=add(row,"input");
    ack.type="checkbox";
    add(row,"span",tr("Gerät geprüft, Druck und Trocknung beendet, Stromversorgung gesichert.",
      "I checked the device, stopped printing and drying, and verified power."));
    const cancel=add(body,"button",tr("Abbrechen","Cancel"));
    cancel.onclick=()=>this.dismiss();
    const apply=add(body,"button",tr("Firmware jetzt installieren","Install firmware now"));
    apply.className="destructive";
    apply.disabled=true;
    const native=add(body,"button",tr("In Home Assistant fortfahren","Continue in Home Assistant"));
    native.disabled=true;
    add(body,"small",tr("Öffnet den HA-Updatedialog. Bestätige dort innerhalb der Freigabezeit.",
      "Opens the HA update dialog. Confirm there before approval expires."));
    ack.onchange=()=>{native.disabled=apply.disabled=!ack.checked || !idle();};
    const stale=tr("Freigabe abgelaufen oder Zustand geändert. Bitte erneut prüfen.",
      "Approval expired or status changed. Review again.");
    const deadline=Date.now()+60000;
    modal.onState=()=>{if(!idle() || Date.now()>deadline)message(stale);};
    native.onclick=async()=>{
      if(native.disabled || !native.isConnected || !ack.checked || !idle() || Date.now()>deadline)return message(stale);
      native.disabled=apply.disabled=true;
      try{
        const result=await call("firmware_arm",{revision:review.revision,confirmed:true});
        if(!idle() || !result?.entity_id?.startsWith("update."))throw Error();
        this.dismiss();
        this.dispatchEvent(new CustomEvent("hass-more-info",{detail:{entityId:result.entity_id},bubbles:true,composed:true}));
      }catch{if(valid())message(stale);}
    };
    apply.onclick=async()=>{
      if(apply.disabled || !apply.isConnected || !ack.checked || !idle() || Date.now()>deadline)return message(stale);
      modal.onState=null;
      message(tr("Auftrag wird übermittelt …","Submitting request …"));
      try{
        const result=await call("firmware_install",{revision:review.revision,confirmed:true});
        if(!result.accepted) throw Error();
        if(valid())message(tr("Auftrag angenommen. Lass das Gerät eingeschaltet und prüfe den Fortschritt am Gerät.",
          "Request accepted. Keep power connected and check progress on the device."));
      }catch{if(valid())message(tr("Keine Bestätigung. Vor einem neuen Versuch den Stand direkt am Gerät prüfen.",
        "No confirmation. Check the device before trying again."));}
    };
    cancel.focus();
  }

  async preferenceDialog(group,title,names,tr) {
    const entity_id=this.config.entity;
    const body=this.openView("preferences",title,tr), modal=this.modal;
    body.classList.add("prefBody");
    modal.origin=".pref-"+group;
    const valid=()=>this.modal===modal && this.source.user?.is_admin && this.config.entity===entity_id &&
      this.source.states[entity_id]?.state==="online";
    modal.onState=()=>{ if (!valid()) this.dismiss(); };
    const call=(action,args={})=>this.source.callWS({type:"anyprinthub/preferences",entity_id,group,action,...args});
    const message=text=>{ body.replaceChildren(); add(body,"p",text).role="status"; };
    const pending=tr("Keine Bestätigung. Bitte den aktuellen Wert am Drucker prüfen.",
      "No confirmation. Check the current value on the printer.");
    const label={
      ...names,spaghetti:["Spaghetti-Erkennung","Spaghetti detection"],foreign:["Fremdkörper","Foreign objects"],
      pause:["Bei Spaghetti pausieren","Pause on spaghetti"],flush:["Spülmenge","Flush volume"],
      spaghetti_level:["Empfindlichkeit · Spaghetti","Sensitivity · Spaghetti"],
      foreign_level:["Empfindlichkeit · Fremdkörper","Sensitivity · Foreign objects"]
    };
    const format=(k,v)=>typeof v==="boolean"?(v?tr("An","On"):tr("Aus","Off")):
      k==="flush"?String(v):[tr("Niedrig","Low"),tr("Mittel","Medium"),tr("Hoch","High")][v];
    message(tr("Aktueller Stand wird abgefragt …","Reading current status …"));
    let result;
    try { result=await call("read"); }
    catch {
      if (valid()) message(tr("Der Status ist gerade nicht verfügbar. Prüfe die Verbindung und öffne die Ansicht erneut.",
        "Status unavailable. Check your connection and reopen this view."));
      return;
    }
    if (!valid()) return;
    body.replaceChildren();
    if (group==="queue") {
      const states={1:["Druckt","Printing"],2:["Fertig","Finished"],3:["Fehlgeschlagen","Failed"],4:["Download","Downloading"]};
      if (!result.items.length) return message(tr("Die Warteschlange ist leer.","The queue is empty."));
      add(body,"small",tr("Momentaufnahme · Nur Anzeige","Snapshot · Read only"));
      const list=add(body,"ol");
      for (const item of result.items) {
        const row=add(list,"li");
        add(row,"b",item.name || tr("Druckauftrag","Print job")).dir="auto";
        const facts=[tr(...(states[item.print_status] || ["Status offen","Status unknown"]))];
        if (Number.isFinite(item.progress)) facts.push(Math.round(item.progress)+" %");
        if (item.remain_time>0) facts.push("≈ "+Math.ceil(item.remain_time)+" min");
        add(row,"small",facts.join(" · "));
      }
      if (result.more) add(body,"small",tr("Erste 50 Aufträge","First 50 jobs"));
      return;
    }
    const {values,revision,reason}=result;
    const explain={
      locked:["Nur Anzeige. Änderungen in den AnyPrintHub-Optionen unter MQTT freigeben.",
              "Read only. Allow changes in AnyPrintHub’s MQTT options."],
      busy:["Nur Anzeige. Druckerstatus, Firmware oder MQTT lassen derzeit keine Änderung zu.",
            "Read only. Printer state, firmware or MQTT currently prevent editing."],
      extended:["Nur Anzeige. Die gemeldeten Einstellungen können nicht sicher überschrieben werden.",
                "Read only. The reported settings cannot be overwritten safely."]
    };
    const render=()=>{
      body.replaceChildren();
      add(body,"small",revision?tr("Eine Einstellung auswählen und vor dem Senden prüfen.",
        "Choose a setting and review before sending."):tr(...explain[reason]));
      for (const field of ["belt","lost_step","break","jam","remaining","spaghetti","spaghetti_level",
                           "pause","foreign","foreign_level","flush"]) {
        if (!(field in values)) continue;
        const old=values[field], name=tr(...label[field]);
        const line=add(body,"div");
        line.className="prefRow";
        add(line,"span",name);
        if (!revision) { add(line,"b",format(field,old)); continue; }
        if (typeof old==="boolean") {
          const edit=add(line,"button",format(field,old));
          edit.setAttribute("aria-label",name+" · "+format(field,old));
          edit.setAttribute("aria-pressed",String(old));
          edit.onclick=()=>review(field,!old);
        } else if (field==="flush") {
          const slider=add(line,"input");
          Object.assign(slider,{type:"range",min:"0",max:"600",step:"10",value:String(old)});
          slider.setAttribute("aria-label",name);
          const display=add(line,"output",old);
          const next=add(body,"button",tr("Änderung prüfen","Review change"));
          next.className="primary";
          next.disabled=true;
          slider.oninput=()=>{ display.value=slider.value; next.disabled=+slider.value===old; };
          next.onclick=()=>review(field,+slider.value);
          add(body,"small",tr("Wert am Drucker von 0 bis 600. Zu wenig Spülmaterial kann Farben vermischen.",
            "Printer scale from 0 to 600. Too little flushing may mix colors."));
        } else {
          const select=add(line,"select");
          select.setAttribute("aria-label",name);
          for (let n=0;n<=2;n++) add(select,"option",format(field,n)).value=String(n);
          select.value=String(old);
          select.onchange=()=>review(field,+select.value);
        }
      }
    };
    const review=(field,value)=>{
      body.replaceChildren();
      const warning=value===false;
      add(body,"strong",tr(...label[field]));
      add(body,"h3",format(field,values[field])+" → "+format(field,value));
      if (warning) add(body,"p",field==="pause"?tr("Es gibt nur noch eine Meldung. Der Druck läuft weiter.",
        "Notification only. Printing will continue."):tr("Diese Schutzfunktion wird ausgeschaltet.",
        "This safeguard will be turned off."));
      if (value===true && ["spaghetti","foreign"].includes(field))
        add(body,"p",field==="spaghetti"?tr("Mittlere Empfindlichkeit mit automatischer Pause.",
          "Medium sensitivity with automatic pause."):tr("Mittlere Empfindlichkeit.","Medium sensitivity."));
      if (field==="flush") add(body,"p",tr("Diese Änderung kann den laufenden Druck beeinflussen.",
        "This change may affect the current print."));
      const back=add(body,"button",tr("Zurück","Back"));
      back.onclick=render;
      const save=add(body,"button",warning?tr("Schutz ausschalten","Disable protection"):tr("Am Drucker speichern","Save on printer"));
      save.className=warning?"destructive":"primary";
      back.focus();
      save.onclick=async()=>{
        if (!valid() || save.disabled) return;
        save.disabled=true;
        message(tr("Wert wird gespeichert und erneut ausgelesen …","Saving and reading back …"));
        try {
          const reply=await call("apply",{revision,field,value,confirmed:true});
          if (valid()) message(reply.verified?tr("Vom Drucker bestätigt.","Confirmed by printer."):pending);
        } catch { if (valid()) message(pending); }
      };
    };
    render();
  }

  async partDialog(tr) {
    const entity_id=this.config.entity;
    const title=tr("Objekte überspringen","Skip objects");
    const body=this.openView("parts",title,tr), modal=this.modal;
    body.classList.add("partPicker");
    modal.origin="button.partOpen";
    const call=(action,args={})=>this.source.callWS({type:"anyprinthub/assistant",action,entity_id,...args});
    const message=text=>{ body.replaceChildren(); add(body,"p",text).role="status"; };
    const changed=tr("Auswahl nicht bestätigt. Prüfe den Drucker und öffne die Liste erneut.",
      "Selection not confirmed. Check the printer and reopen the list.");
    message(tr("Objekte und Druckerstatus werden geprüft …","Checking objects and printer status …"));
    const valid=()=>this.modal===modal && this.config.entity===entity_id &&
      this.source.user?.is_admin && this.source.states[entity_id]?.attributes.hardware_control?.printing;
    try {
      const result=await call("inspect");
      if (!valid()) return message(changed);
      if (result.reason) return message(result.reason==="single"?tr("Nur ein Objekt in dieser Datei.","Only one object in this file."):
        result.reason==="firmware"?tr("Firmware unterstützt das Überspringen nicht.","Firmware does not support skipping."):
        tr("Diese Datei erlaubt kein Überspringen.","This file does not support skipping."));
      const {items,skipped,revision}=result;
      const chosen=new Set();
      const render=()=>{
        message(tr("Wähle die fehlerhaften Teile aus. Mindestens ein Teil muss weitergedruckt werden.",
          "Select defective parts. At least one part must continue printing."));
        const list=add(body,"div");
        const next=add(body,"button",tr("Auswahl prüfen","Review selection"));
        next.className="primary";
        const update=()=>{ next.disabled=!chosen.size || chosen.size+skipped.length>=items.length; };
        items.forEach((name,i)=>{
          const row=add(list,"label");
          const check=add(row,"input");
          check.type="checkbox";
          check.disabled=skipped.includes(i);
          check.checked=check.disabled || chosen.has(i);
          row.append(icon("cube"));
          add(row,"span",name+(check.disabled?tr(" · übersprungen"," · skipped"):"")).dir="auto";
          check.onchange=()=>{ if (check.checked) chosen.add(i); else chosen.delete(i); update(); };
        });
        update();
        next.onclick=()=>{
          if (!valid()) return message(changed);
          const indices=[...chosen];
          message(tr("Diese Teile werden für den Rest des Drucks ausgelassen. Das ist endgültig.",
            "These parts will be skipped for the rest of the print. This is permanent."));
          add(body,"b",this.source.states[entity_id].attributes.device_profile?.model || entity_id);
          for (const index of indices) add(body,"p",items[index]).prepend(icon("cube"));
          add(body,"button",tr("Zurück","Back")).onclick=render;
          const confirm=add(body,"button",tr("Endgültig überspringen","Skip permanently"));
          confirm.className="destructive";
          confirm.onclick=async()=>{
            if (!valid()) return message(changed);
            message(tr("Auswahl wird geprüft …","Rechecking selection …"));
            try {
              const reply=await call("skip",{indices,revision,confirmed:true});
              message(reply.sent?tr("Gesendet. Prüfe die Ausführung am Drucker.","Sent. Verify on the printer."):changed);
            } catch { message(changed); }
          };
        };
      };
      render();
    } catch { message(changed); }
  }

  workbenchSection(card,a,tr,active) {
    const w=a.workbench || {};
    const issue=w.issue;
    if (issue?.code) {
      const row=add(card,"section");
      row.className="wbIssue";
      row.setAttribute("role","status");
      add(row,"b",tr("Gerätefehler ","Printer error ")+issue.code).prepend(icon("info"));
      const description=(german(this.source)?issue.de:issue.en) || issue.en || issue.de;
      add(row,"div",description?.text || tr("Bitte prüfe die Meldung am Drucker.","Check the printer display."));
      if (/^https:\/\/(?:wiki|help)\.anycubic\.com\/[A-Za-z0-9_./%~-]+$/.test(description?.url)) {
        const link=add(row,"a",tr("Hilfe von Anycubic","Anycubic help"));
        link.href=description.url;
        link.target="_blank";
        link.rel="noopener noreferrer";
      }
    }
    const items=[];
    const chip=(symbol,label,value)=>items.push([symbol,label,value]);
    const device=a.device_profile || {};
    if (typeof device.camera==="boolean") chip("camera",tr("Kamera","Camera"),
      device.camera?tr("Erkannt","Detected"):tr("Getrennt","Disconnected"));
    if (typeof device.usb==="boolean") chip("usb","USB",device.usb?tr("Erkannt","Detected"):tr("Getrennt","Disconnected"));
    if (!active) {
      for (const k of ["fan_speed_pct","aux_fan_speed_pct","box_fan_level"]) {
        if (Number.isFinite(a[k])) chip("fan",tr(...hardwareNames[k]),hardwareLabel(k,a[k],{},tr));
      }
    }
    const video={initFailed:["Start fehlgeschlagen","Initialization failed"],pushFailed:["Streamfehler","Stream failed"],
      connectError:["Verbindungsfehler","Connection failed"],pushStarted:["Stream gestartet","Stream started"],
      pushStopped:["Stream beendet","Stream stopped"],initSuccess:["Bereit","Ready"]};
    if (Object.hasOwn(video,w.video)) chip("live",tr("Letzte Videomeldung","Last video event"),tr(...video[w.video]));
    const steps={pid_calibration:["PID-Abgleich","PID tuning"],shaper_calibration:["Resonanzausgleich","Resonance compensation"],
      auto_leveling:["Nivellierung","Leveling"],active_noise_reduction:["Geräuschreduzierung","Noise reduction"]};
    const states={running:["Läuft","Running"],idle:["Leerlauf","Idle"],pending:["Wartet","Pending"],
      completed:["Abgeschlossen","Completed"],failed:["Fehlgeschlagen","Failed"],heating:["Aufheizen","Heating"],
      extruding:["Fördert","Extruding"],switching:["Kanalwechsel","Switching channel"]};
    if (Object.hasOwn(states,w.calibration)) {
      const step=Object.hasOwn(steps,w.step)?steps[w.step]:states[w.calibration];
      chip("level",tr("Kalibrierung","Calibration"),tr(...step)+(w.remaining!=null?" · "+w.remaining+" s":""));
    }
    if (Object.hasOwn(states,w.extruder)) chip("nozzle","Extruder",tr(...states[w.extruder]));
    if (w.channel!=null) chip("reel",tr("Kanalindex","Channel index"),w.channel);
    if (w.filament) chip("reel",tr("Filament im Extruder","Filament in extruder"),
      w.filament==="on"?tr("Erkannt","Detected"):tr("Nicht erkannt","Not detected"));
    if (!items.length) return;
    const group=add(card,"section");
    group.className="wbStrip";
    for (const [symbol,label,value] of items) {
      const part=add(group,"div");
      part.append(icon(symbol));
      const text=add(part,"span");
      add(text,"small",label);
      add(text,"b",value);
    }
  }

  hardwareSection(card,a,tr) {
    const view = a.hardware_control;
    if (!view?.items) return;
    const section = add(card,"section");
    section.className = "hardware";
    const locks = {
      busy:tr("Profile sind nur im Leerlauf änderbar.","Profiles can only be changed when idle."),
      ace:tr("Zuerst den ACE-Vorgang abschließen.","Complete the ACE operation first."),
      ai:tr("Die KI-Erkennung verwaltet das Licht.","AI detection manages lighting."),
      cloud:tr("Auf die Cloud-Verbindung warten.","Waiting for the cloud connection."),
      waiting:tr("Warte auf Gerätemeldung …","Waiting for device report …")
    };
    const reasons = new Set();
    for (const tuning of [false,true]) {
      const keys = Object.keys(hardwareNames).filter(k => view.items[k] &&
        tuning === !(k.endsWith("_light") || k.endsWith("_selection")));
      if (!keys.length) continue;
      add(section,"h4",tuning ? tr("Laufenden Druck anpassen","Adjust print") : "Hardware");
      const grid = add(section,"div");
      grid.className = "hardwareGrid";
      for (const key of keys) {
        const item = view.items[key];
        const name = tr(...hardwareNames[key]);
        const label = hardwareLabel(key,item.current,item,tr);
        const b = add(grid,"button");
        b.type = "button";
        b.dataset.control = key;
        b.setAttribute("aria-label",name+" · "+label);
        b.append(hardwareIcon(key,item.current));
        const text = add(b,"span");
        add(text,"small",name);
        add(text,"b",label);
        if (item.locked) {
          reasons.add(locks[item.locked]);
          b.disabled = true;
          b.title = locks[item.locked];
          b.append(icon("lock"));
        } else {
          b.append(icon("chevron"));
          b.onclick = () => this.hardwareDialog(key,view,tr);
        }
      }
    }
    const feedback = view.feedback;
    if (feedback && hardwareNames[feedback.action]) {
      const status = feedback.status === "confirmed" ? tr("Wert bestätigt","Value confirmed") :
        feedback.status === "waiting" ? locks.waiting : tr("Nicht bestätigt. Am Gerät prüfen.","Unconfirmed. Check printer.");
      reasons.delete(locks.waiting);
      reasons.add(tr(...hardwareNames[feedback.action])+" · "+status);
    }
    for (const text of reasons) {
      const hint = add(section,"div",text);
      hint.className = "aceNote";
      hint.setAttribute("role","status");
    }
  }

  hardwareDialog(action,view,tr) {
    const entity_id = this.config.entity;
    const printer = this.source.states[entity_id].attributes;
    const {revision,items} = view, item = items[action];
    const title = tr(...hardwareNames[action]);
    const body = this.openView("hardware",title,tr);
    const modal = this.modal;
    modal.origin = '[data-control="'+action+'"]';
    body.classList.add("aceForm","hardwareForm");
    const format = value => hardwareLabel(action,value,item,tr);
    const button = (parent,symbol,text,click) => {
      const b = iconButton(parent,symbol,text,click);
      b.append(document.createTextNode(text));
      return b;
    };
    const reset = () => {
      body.replaceChildren();
      body.scrollTop = 0;
      add(body,"p",(printer.friendly_name || printer.device_profile.model).replace(/^AnyPrintHub /,""));
    };
    const message = text => {
      if (this.modal !== modal) return;
      modal.onState = null;
      reset();
      add(body,"div",text).setAttribute("role","status");
      button(body,"yes",tr("Schließen","Close"),() => this.dismiss()).focus();
    };
    const changed = tr("Der Zustand hat sich geändert. Bitte öffne die Auswahl erneut.",
                       "The state changed. Please reopen the controls.");
    const valid = state => state?.state === "online" && state.attributes.hardware_control?.revision === revision;
    modal.onState = state => { if (!valid(state)) message(changed); };
    const profile = action.endsWith("_selection"), lamp = action.endsWith("_light");
    let value = item.current;
    const summary = (target,caption,setting) => {
      const line = add(target,"div");
      line.className = "hwValue";
      line.append(hardwareIcon(action,setting));
      const info = add(line,"span");
      add(info,"small",caption);
      add(info,"b",format(setting));
    };
    const review = () => {
      if (value === item.current) return;
      reset();
      const panel = add(body,"div");
      panel.className = "aceReview";
      summary(panel,tr("Bisher","Current"),item.current);
      summary(panel,tr("Neu","New"),value);
      if (profile) add(body,"p",tr("Nur das Profil wird gespeichert. Prüfe, ob es zum eingebauten Teil passt.",
        "Only the profile will be saved. Check it matches the installed part."));
      else if (!lamp) add(body,"p",tr("Ändert den laufenden Druck. Prüfe Material und Einstellungen vor Ort.",
        "This changes the current print. Check the material and settings at the printer."));
      const back = button(body,"back",tr("Zurück","Back"),form);
      const send = button(body,"yes",tr("Jetzt bestätigen","Confirm now"),async () => {
        if (send.disabled || !send.isConnected || modal !== this.modal) return;
        if (!valid(this.source.states[entity_id])) return message(changed);
        modal.onState = null;
        send.disabled = back.disabled = true;
        send.textContent = tr("Wird gesendet …","Sending …");
        try {
          await this.source.callWS({type:"anyprinthub/hardware",entity_id,action,value,revision,confirmed:true});
          message(tr("Anfrage angenommen. Die Karte zeigt die Rückmeldung des Geräts.",
                     "Request accepted. Check the card for device feedback."));
        } catch {
          message(tr("Änderung nicht bestätigt. Bitte prüfe Gerät, Auftrag und Steuerrechte vor einem erneuten Versuch.",
                     "Change unconfirmed. Check device, job and permissions before retrying."));
        }
      });
      send.classList.add("primary");
      back.focus();
    };
    const form = () => {
      reset();
      if (lamp) {
        summary(body,tr("Gemeldet","Reported"),item.current);
        if (item.reported_at) add(body,"p",tr("Letzte Meldung · ","Last report · ")+
          new Date(item.reported_at).toLocaleString(tr("de","en")));
        else if (item.current == null) add(body,"p",tr("Noch keine Lichtmeldung. Wähle den gewünschten Zustand.",
          "No light report yet. Choose the desired state."));
      }
      if (lamp || item.options) {
        const choices = lamp ? [true,false] : profile ? item.options : Object.keys(item.options).map(Number);
        const grid = add(body,"div");
        grid.className = "hwChoices"+(action === "build_plate_selection" ? " plates" : "");
        for (const option of choices) {
          const b = add(grid,"button");
          b.type = "button";
          b.append(hardwareIcon(action,option));
          if (action === "nozzle_selection") {
            const [material,diameter] = format(option).split(" · ");
            const label = add(b,"span");
            add(label,"b",diameter);
            add(label,"small",material);
          } else add(b,"span",format(option));
          b.setAttribute("aria-label",format(option));
          if (option === item.current) {
            b.setAttribute("aria-current","true");
            b.append(icon("yes"));
            b.disabled = true;
          }
          b.onclick = () => { value = option; review(); };
        }
        return;
      }
      summary(body,tr("Aktueller Sollwert","Current setting"),item.current);
      add(body,"p",title+" · "+format(item.min)+" – "+format(item.max));
      const row = add(body,"div");
      row.className = "hwStepper";
      const move = step => {
        if (!input.checkValidity()) return;
        input.value = Math.max(item.min, Math.min(item.max, input.valueAsNumber + step));
        update();
      };
      const minus = iconButton(row,"no",tr("Verringern","Decrease"),() => move(-1));
      const input = add(row,"input");
      Object.assign(input,{type:"number",inputMode:"numeric",required:true,min:item.min,max:item.max,step:1,value});
      input.setAttribute("aria-label",title);
      const plus = iconButton(row,"plus",tr("Erhöhen","Increase"),() => move(1));
      const range = add(body,"input");
      Object.assign(range,{type:"range",min:item.min,max:item.max,step:1,value});
      range.setAttribute("aria-label",title);
      const next = button(body,"yes",tr("Änderung prüfen","Review change"),review);
      next.classList.add("primary");
      const update = () => {
        const ok = input.checkValidity();
        if (ok) range.value = value = input.valueAsNumber;
        minus.disabled = !ok || value <= item.min;
        plus.disabled = !ok || value >= item.max;
        next.disabled = !ok || value === item.current;
        next.lastChild.textContent = ok ? tr("Prüfen · ","Review · ")+format(value) : tr("Wert prüfen","Check value");
        next.setAttribute("aria-label",next.textContent);
      };
      input.oninput = update;
      range.oninput = () => { input.value = range.value; update(); };
      update();
    };
    form();
  }

  async materialDialog(box,slot,tr) {
    const entity_id=this.config.entity;
    const name=box===-1?tr("Intern ","Internal ")+slot.local_slot:"ACE "+(box+1)+tr(" · Fach "," · Bay ")+slot.local_slot;
    const body=this.openView("material",name,tr), modal=this.modal;
    body.classList.add("aceForm","materialForm");
    modal.origin='[data-ace="'+(box+1)+'-'+slot.local_slot+'"]';
    const current=()=>{
      const state=this.source.states[entity_id];
      const item=Object.values(state?.attributes?.filament || {}).find(g=>g.box_id===box)?.spool_info?.[slot.local_slot-1];
      return this.modal===modal && this.config.entity===entity_id && this.source.user?.is_admin && state?.state==="online" &&
        item?.spool_loaded && !item.reserved_by_ace && item.display_slot===slot.display_slot &&
        item.material_type===slot.material_type && String(item.color)===String(slot.color);
    };
    const call=(action,args={})=>this.source.callWS({type:"anyprinthub/preferences",group:"slot",
      entity_id,box,slot:slot.local_slot,action,...args});
    const message=text=>{body.replaceChildren();add(body,"p",text).role="status";};
    const button=(key,title,click,primary=false)=>{
      const b=iconButton(body,key,title,click);b.append(title);
      if(primary) b.classList.add("primary");
      return b;
    };
    const openRoll=()=>button("reel",tr("Rolle, Hersteller & Restmenge","Spool, brand & balance"),()=>this.spoolView(tr,slot.display_slot));
    const stale=tr("Belegung geändert. Bitte öffne das Fach erneut.","Slot changed. Please reopen it.");
    let invalid=false;
    modal.onState=()=>{ if(!current()){ invalid=true;message(stale); } };
    message(tr("Spule wird geprüft …","Checking spool …"));
    let result;
    try { result=await call("read"); }
    catch {
      if(!invalid && current()){
        message(tr("Profil derzeit nicht verfügbar. Bitte Belegung und Verbindung prüfen.",
          "Profile unavailable. Check the slot and connection."));
        openRoll();
      }
      return;
    }
    if(invalid || !current()) return;
    const {values:v,profiles,revision,reason,reference,roll}=result;
    if(v.material!==slot.material_type || String(v.color)!==String(slot.color)) return message(stale);
    const hex=rgb=>"#"+rgb.slice(0,3).map(n=>n.toString(16).padStart(2,"0")).join("");
    const fmt=n=>n.toLocaleString(this.source.language,{maximumFractionDigits:2});
    const money=n=>n.toLocaleString(this.source.language,{style:"currency",currency:"EUR"});
    const kinds={solid:tr("Einfarbig","Solid"),gradient:tr("Farbverlauf","Gradient"),glow:tr("Nachleuchtend","Glow in the dark"),clear:tr("Transparent","Transparent")};
    const active=v.icon===3?"glow":v.icon===1||v.icon===2?"gradient":v.colors[0][3]===0?"clear":"solid";
    let brand=v.brand || "anycubic",material=v.material,kind=active,orientation=v.icon===2?2:1;
    let colors=v.colors.map(hex);
    const profile=()=>({
      material,brand,icon:kind==="gradient"?orientation:kind==="glow"?3:0,
      colors:colors.slice(0,kind==="gradient"?4:kind==="glow"?2:1).map(c=>[...c.slice(1).match(/../g).map(x=>parseInt(x,16)),kind==="clear"?0:255])
    });
    const check=()=>{
      const data=profile();
      body.replaceChildren();
      add(body,"h3",tr("Änderung prüfen","Review change"));
      add(body,"p",name+" · "+v.material+" → "+(brand==="generic"?"Generic":"Anycubic")+" "+material);
      const swatch=add(body,"div");swatch.className="threadPreview";swatch.style.background=threadPaint(data.colors,data.icon);
      add(body,"strong",kinds[kind]+" · "+data.colors.map(hex).join(" → ").toUpperCase());
      add(body,"p",tr("Speichert nur die Materialdaten am Drucker. Bitte danach die lokale Rollenzuordnung prüfen.",
        "Updates material details on the printer. Check the local spool assignment afterwards."));
      const back=button("back",tr("Zurück","Back"),render);
      const send=button("save",tr("Am Drucker speichern","Save on printer"),async()=>{
        if(invalid || !current() || send.disabled || !send.isConnected) return;
        send.disabled=true;modal.onState=null;
        message(tr("Speichern und Rückmeldung prüfen …","Saving and checking feedback …"));
        let ok=false;
        try { ok=(await call("apply",{profile:data,revision,confirmed:true})).verified; } catch {}
        if(this.modal===modal) message(ok?tr("Profil bestätigt.","Profile confirmed."):
          tr("Keine eindeutige Rückmeldung. Bitte das Fach am Drucker prüfen.","Unconfirmed. Check the slot on the printer."));
      },true);
      back.focus();
    };
    const render=()=>{
      body.replaceChildren();
      const preview=add(body,"div"); preview.className="profileReel";
      const ring=add(preview,"div");ring.className="spool";
      const coil=add(ring,"div");coil.className="coil";add(coil,"b",slot.display_slot);
      const info=add(preview,"div");
      const caption=add(info,"strong",v.material);
      const hint=add(info,"small",kinds[active]);
      const paint=()=>coil.style.setProperty("--filament",threadPaint(profile().colors,profile().icon));
      paint();
      if(roll){
        const facts=add(body,"div");facts.className="rollFacts";
        for(const [key,val] of [[tr("Übrig","Left"),(roll.estimated?"≈ ":"")+fmt(roll.remaining)+" g"],
          [tr("Verbraucht","Used"),roll.used==null?"—":fmt(roll.used)+" g"],[tr("Preis/kg","Price/kg"),roll.price==null?"—":money(roll.price)]]){
          const fact=add(facts,"div");add(fact,"small",key);add(fact,"b",val);
        }
        const bar=add(body,"progress");bar.max=roll.capacity;bar.value=roll.remaining;
        bar.setAttribute("aria-label",tr("Restgewicht","Remaining weight"));
      } else add(body,"small",tr("Noch keine lokale Rolle zugeordnet.","No local spool assigned yet."));
      openRoll();
      if(box>=0 && this.source.states[entity_id]?.attributes?.ace_control?.boxes?.[box]){
        const group=this.source.states[entity_id].attributes.filament[box===0?"ace_spools":"secondary_ace_spools"];
        button("ace",tr("ACE-Fach bedienen","ACE bay controls"),()=>this.aceDialog(box,group,slot,"slot",tr));
      }
      if(reason==="readonly"){
        add(body,"p",tr("Dieses Profil ist schreibgeschützt oder nicht vollständig gemeldet.",
          "This profile is read-only or incomplete."));return;
      }
      if(!revision){
        const note=add(body,"p",reason==="locked"?tr("Vorschau · Änderungen am Drucker kannst du in den AnyPrintHub-Optionen unter MQTT freigeben.",
          "Preview · Enable printer profile editing in AnyPrintHub’s MQTT options."):
          tr("Vorschau · Änderungen erfordern Leerlauf, Firmwaredaten und MQTT.","Preview · Editing requires idle state, firmware data and MQTT."));
        note.className="modeHint";note.prepend(icon("lock"));
      }
      const dropdown=(label,items,selected,change)=>{
        const field=add(body,"label",label), select=add(field,"select");
        for(const [key,title] of items) select.add(new Option(title,key));
        select.value=selected;select.onchange=()=>change(select.value);
        return select;
      };
      dropdown(tr("Druckerprofil","Printer preset"),[["anycubic","Anycubic"],["generic","Generic · PETG"]],brand,value=>{
        brand=value;if(!profiles[brand].includes(material))material=profiles[brand][0];render();
      });
      const types=profiles[brand].map(x=>[x,x]);
      if(!profiles[brand].includes(material)) types.unshift(["",tr("Profil wählen","Select profile")]);
      dropdown(tr("Materialprofil","Material profile"),types,profiles[brand].includes(material)?material:"",x=>{material=x;update();});
      const ref=add(body,"small");
      dropdown(tr("Farbe","Color"),Object.entries(kinds),kind,x=>{
        kind=x;
        if(kind==="clear") colors=["#ffffff"];
        if((kind==="gradient" || kind==="glow") && colors.length===1) colors.push(colors[0]==="#ffffff"?"#347add":"#ffffff");
        render();
      });
      if(kind==="gradient") dropdown(tr("Richtung","Direction"),
        [["1",tr("Von unten nach oben","Bottom to top")],["2",tr("Von links nach rechts","Left to right")]],
        String(orientation),x=>{orientation=Number(x);update();});
      const palette=add(body,"div");palette.className="tintList";
      colors.slice(0,kind==="gradient"?4:kind==="glow"?2:1).forEach((value,i)=>{
        const line=add(palette,"label");
        if(kind==="glow")add(line,"span",i?tr("Nacht","Night"):tr("Tag","Day"));
        const sample=add(line,"input");sample.type="color";sample.value=value;
        sample.setAttribute("aria-label",tr("Farbe ","Color ")+(i+1));
        const code=add(line,"input");code.type="text";code.value=value.toUpperCase();code.maxLength=7;
        code.setAttribute("aria-label","Hex "+(i+1));code.spellcheck=false;
        if(kind==="clear"){
          sample.disabled=code.disabled=true;
          const toggle=add(line,"button",tr("Weiß / Schwarz","White / Black"));
          toggle.onclick=()=>{colors[0]=colors[0]==="#ffffff"?"#000000":"#ffffff";render();};
        }
        sample.oninput=()=>{code.value=sample.value.toUpperCase();code.oninput();};
        code.oninput=()=>{
          const ok=/^#[0-9a-f]{6}$/i.test(code.value);
          code.setAttribute("aria-invalid",String(!ok));
          if(ok) colors[i]=sample.value=code.value.toLowerCase();
          update();
        };
      });
      if(kind==="gradient"){
        if(colors.length<4)button("plus",tr("Farbe hinzufügen","Add color"),()=>{colors.push("#f3b61c");render();});
        if(colors.length>2)button("no",tr("Letzte Farbe entfernen","Remove last color"),()=>{colors.pop();render();});
      }
      const next=revision?button("yes",tr("Änderung prüfen","Review changes"),check,true):null;
      const update=()=>{
        paint();caption.textContent=material || tr("Profil wählen","Select profile");
        hint.textContent=kinds[kind]+" · "+profile().colors.map(hex).join(" → ").toUpperCase();
        const t=brand==="anycubic" && reference?.[material];
        ref.textContent=t?tr("Slicer-Richtwert · ","Slicer reference · ")+t+tr(" °C · Keine Temperaturänderung"," °C · No temperature change"):"";
        if(next) next.disabled=!profiles[brand].includes(material) || !!palette.querySelector('[aria-invalid="true"]') ||
          Object.entries(profile()).every(([k,x])=>JSON.stringify(v[k])===JSON.stringify(x));
      };
      update();
    };
    render();
  }

  aceDialog(box, group, slot, mode, tr) {
    const entity_id = this.config.entity;
    const a = this.source.states[entity_id].attributes;
    const control = a.ace_control, actions = control.boxes[box], revision = control.revision;
    const name = "ACE " + (box + 1);
    const title = slot ? name + " · Slot " + slot.display_slot :
      name + " · " + (mode === "refill" ? tr("Nachfüllen","Refill") : tr("Trocknung","Drying"));
    const body = this.openView("ace", title, tr);
    this.modal.origin = slot ? '[data-ace="'+(box+1)+'-'+slot.local_slot+'"]' :
      '[data-unit="'+box+'"] button.'+({dry:"bed",stop:"stop",refill:"refill"}[mode]);
    const modal = this.modal;
    body.classList.add("aceForm");
    const printer = (a.friendly_name || a.device_profile?.model || "AnyPrintHub").replace(/^AnyPrintHub /, "");
    const location = [printer, name, slot && tr("Fach ","Bay ") + slot.local_slot].filter(Boolean).join(" · ");
    const hint = text => add(body,"p",text);
    const button = (parent, key, label, fn, primary=false) => {
      const node = iconButton(parent,key,label,fn);
      node.append(document.createTextNode(label));
      if (primary) node.classList.add("primary");
      return node;
    };
    const reset = () => {
      body.replaceChildren();
      body.scrollTop = 0;
      const label = add(body,"p",location);
      label.className = "location";
    };
    const notice = message => {
      if (this.modal !== modal) return;
      modal.onState = null;
      reset();
      const p = hint(message);
      p.setAttribute("role","status");
      button(body,"yes",tr("Schließen","Close"),() => this.dismiss()).focus();
    };
    const stale = tr("Der Zustand hat sich geändert. Bitte öffne die Steuerung erneut.",
                     "The state changed. Please reopen the controls.");
    modal.onState = state => {
      if (state?.state !== "online" || state.attributes.ace_control?.revision !== revision) notice(stale);
    };
    const review = (action, args, label, detail, warning) => {
      reset();
      const panel = add(body,"div");
      panel.className = "aceReview";
      add(panel,"strong",label);
      add(panel,"div",detail);
      if (warning) hint(warning);
      const back = button(body,"back",tr("Zurück","Back"),mode === "refill" || mode === "stop" ? () => this.dismiss() : form);
      const send = button(body,"yes",action === "preset" ? tr("Vorgabe speichern","Save preset") :
        tr("Jetzt bestätigen","Confirm now"),async () => {
        if (send.disabled || this.modal !== modal || !send.isConnected) return;
        const state = this.source.states[entity_id];
        if (state?.state !== "online" || state.attributes.ace_control?.revision !== revision) return notice(stale);
        send.disabled = back.disabled = true;
        modal.onState = null;
        send.textContent = tr("Wird gesendet …","Sending …");
        try {
          await this.source.callWS({type:"anyprinthub/ace",entity_id,revision,box,action,args,confirmed:true});
          notice(action === "preset" ? tr("Vorgabe gespeichert. Die Trocknung bleibt unverändert.",
            "Preset saved. Drying is unchanged.") : action === "feed" ?
            tr("Anfrage angenommen. Beobachte den Einzug vor Ort und tippe anschließend auf „Einzug abschließen“.",
               "Request accepted. Watch the feed at the printer, then tap Finish feeding.") :
            tr("Anfrage angenommen. Prüfe den tatsächlichen Zustand auf der Karte und am Gerät.",
               "Request accepted. Check the actual state on the card and at the printer."));
        } catch {
          notice(action === "preset" ? tr("Speichern fehlgeschlagen.","Could not save preset.") :
            tr("Aktion nicht bestätigt. Bitte zuerst den Gerätezustand und deine Berechtigung prüfen.",
               "Action unconfirmed. Check device state and permissions before trying again."));
        }
      },true);
      back.focus();
    };
    const presetName = n => tr("Vorgabe ","Preset ") + n;
    const duration = m => [m >= 60 && Math.floor(m/60) + " h", m % 60 && m%60 + " min"].filter(Boolean).join(" ");
    const summary = v => v.temperature + " °C · " + duration(v.minutes);
    let setting = {temperature:45,minutes:240}, chosen = 0;
    let material = slot?.material_type, rgb = slot?.color;
    const form = () => {
      reset();
      if (mode === "refill") {
        const enable = !group.auto_feed;
        return review("refill",{enabled:enable},enable ? tr("Nachfüllen einschalten","Enable refill") :
          tr("Nachfüllen ausschalten","Disable refill"),name,
          tr("Bei leerer Spule kann der ACE automatisch auf eine passende Spule wechseln. Prüfe Material und Farbe.",
             "When a spool runs out, the ACE can switch to a matching spool. Check material and color."));
      }
      if (mode === "stop") return review("stop",{},tr("Trocknung stoppen","Stop drying"),name,
        tr("Nur die Trocknung dieser Box wird beendet.","Only this unit will stop drying."));
      if (mode === "dry") {
        // Shared getMaterialDryList profiles for ACE models 40001 and 40002.
        const profiles=new Map();
        for (const [temperature,hours,types] of [
          [50,8,["PLA","PLA+","PLA HIGH SPEED"]],
          [55,8,["PLA-CF","PLA SILK","PLA MARBLE","PLA GALAXY","PLA GLOW","PLA MATTE","PLA METAL"]],
          [60,8,["PETG","TPU","TPU 95A"]],
          [65,8,["PETG-CF","TPU FOR ACE"]],
          [65,24,["ASA","ABS","PVA","PA","PA6-CF","PET-CF","PC","PC-CF","PC-GF","PAHT-CF"]]
        ]) for (const type of types) profiles.set(type,[temperature,hours*60]);
        const occupied=group.spool_info.filter(s=>s?.spool_loaded!==false && !s?.reserved_by_ace);
        const types=[...new Set(occupied.map(s=>s?.spool_loaded===true ?
          String(s.material_type || "?").trim().toUpperCase().replace(/\s+/g," ").replace(/\s+\+$/,"+") : "?"))];
        const ratings=types.map(t=>profiles.get(t)).filter(Boolean).sort((a,b)=>a[0]-b[0] || a[1]-b[1]);
        const limit=ratings[0];
        const known=limit && ratings.length===types.length;
        const safe=known && limit[0]<=55 && limit[1]<=720;
        const guide=add(body,"div");
        guide.className="dryGuide";
        add(guide,"strong",types.join(" · ") || tr("Keine Spule erkannt","No spool detected")).prepend(icon("reel"));
        if (types.length>1 && (!known || ratings.some(r=>r[0]!==limit[0] || r[1]!==limit[1])))
          add(guide,"p",tr("Mischbestückung. Richte dich nach der empfindlichsten Spule.",
          "Mixed materials. Follow the limits of the most sensitive spool."));
        if (safe) {
          const recommendation={temperature:limit[0],minutes:limit[1]};
          button(guide,"temperature",tr("Vorschlag übernehmen · ","Use suggestion · ")+summary(recommendation),()=>{
            temp.value=limit[0]; time.value=limit[1]; chosen=0; update();
          });
          add(guide,"small",tr("Richtwert aus dem Slicer. Prüfe die Angaben auf der Spule.",
            "Slicer reference. Check the spool label."));
        } else if (known) {
          add(guide,"p",tr("Slicer-Richtwert · ","Slicer reference · ")+summary({temperature:limit[0],minutes:limit[1]}));
          add(guide,"small",tr("Außerhalb des Bedienbereichs. Kein automatischer Vorschlag.",
            "Outside the control range. No automatic suggestion."));
        } else add(guide,"small",tr("Kein eindeutiges Profil. Prüfe Material und Herstellerangaben.",
          "No matching profile. Check material and manufacturer specifications."));
        const warning=add(guide,"div");
        warning.className="limit";
        warning.role="status";
        const presets = add(body,"div");
        presets.className = "aceGrid presets";
        const buttons = control.presets.map((value,i) => {
          const btn = add(presets,"button");
          btn.type = "button";
          add(btn,"span",presetName(i+1));
          add(btn,"strong",value ? summary(value) : tr("Frei","Empty"));
          btn.disabled = !value && !this.source.user?.is_admin;
          btn.onclick = () => {
            chosen = i+1;
            if (value) setting = {...value};
            temp.value = setting.temperature;
            time.value = setting.minutes;
            update();
          };
          return btn;
        });
        const grid = add(body,"div");
        grid.className = "aceGrid";
        const field = (key,label,min,max) => {
          const wrap = add(grid,"label");
          wrap.append(icon(key),document.createTextNode(" "+label));
          const input = add(wrap,"input");
          Object.assign(input,{type:"number",inputMode:"numeric",min,max,step:1,required:true});
          input.oninput = () => update();
          add(wrap,"small",min+" – "+max);
          return input;
        };
        const temp = field("temperature",tr("Sollwert (°C)","Target (°C)"),40,55);
        const time = field("clock",tr("Dauer (min)","Time (min)"),30,720);
        temp.value = setting.temperature;
        time.value = setting.minutes;
        const save = this.source.user?.is_admin && button(body,"save",tr("Vorgabe speichern","Save preset"),
          () => review("preset",{number:chosen,setting},presetName(chosen),summary(setting),
            tr("Gilt für alle Drucker dieses Kontos. Eine bisherige Vorgabe wird ersetzt.",
               "Applies to all printers on this account. Replaces an existing preset.")));
        const start = button(body,"bed",tr("Trocknen","Dry"),() =>
          review("dry",setting,tr("Trocknung starten","Start drying"),summary(setting),
            (warning.textContent?warning.textContent+" ":"")+tr("Alle Spulen in dieser Box werden erwärmt. Prüfe die Temperaturfreigabe für jede Spule.",
               "All spools in this unit will be heated. Check the temperature rating of each spool.")),true);
        const update = () => {
          const ok = temp.checkValidity() && time.checkValidity();
          const over=ok && limit && (temp.valueAsNumber>limit[0] || time.valueAsNumber>limit[1]);
          warning.textContent=over?tr("Über dem Slicer-Richtwert für mindestens eine Spule.",
            "Above the slicer reference for at least one spool."):"";
          if (ok) setting = {temperature:temp.valueAsNumber,minutes:time.valueAsNumber};
          buttons.forEach((b,i) => b.setAttribute("aria-pressed",String(chosen === i+1)));
          if (save) {
            save.hidden = !chosen;
            save.disabled = !ok;
            save.lastChild.textContent = presetName(chosen) + tr(" speichern"," · Save");
          }
          start.disabled = !ok;
          start.lastChild.textContent = ok ? tr("Trocknen · ","Dry · ")+summary(setting) :
            tr("Werte prüfen","Check values");
          start.setAttribute("aria-label",start.textContent);
          if (save) save.setAttribute("aria-label",save.textContent);
        };
        update();
        if (save) hint(tr("Wähle eine Vorgabe, um sie zu laden oder zu speichern.",
                          "Select a preset to load or save it."));
        return;
      }
      const n = slot.local_slot;
      const reel = add(body,"div");
      reel.className = "aceReel";
      const wheel = add(reel,"div");
      wheel.className = "spool";
      const coil = add(wheel,"div");
      coil.className = "coil";
      add(coil,"b",slot.display_slot);
      if (slot.color) coil.style.setProperty("--filament","rgb("+slot.color.join(",")+")");
      const desc = add(reel,"div");
      add(desc,"strong",slot.material_type || tr("Spule","Spool"));
      add(desc,"div",slot.fed ? tr("Eingezogen","Fed") : tr("Belegt","Occupied"));
      if(this.source.user?.is_admin && slot.material_type)
        button(body,"reel",tr("Rolle, Hersteller & Restmenge","Spool, brand & balance"),()=>this.spoolView(tr,slot.display_slot));
      for (const [action,key,label] of [["finish","yes",tr("Einzug abschließen","Finish feeding")],
        ["feed","down",tr("Einziehen","Feed")],["retract","up",tr("Zurückziehen","Retract")]]) {
        if (actions[action]?.includes(n)) button(body,key,label,() =>
          review(action,{slot:n},label,"Slot "+slot.display_slot+" · "+(slot.material_type || name),
            action === "feed" ? tr("Düse und Antrieb können heiß werden oder sich bewegen. Bleib vor Ort und schließe den Einzug anschließend manuell ab.",
              "The nozzle can heat up and parts can move. Stay at the printer and finish feeding manually afterwards.") :
              tr("Prüfe den Filamentweg vor Ort. Halte Abstand zu heißen und beweglichen Teilen.",
                 "Check the path at the printer. Keep clear of hot and moving parts.")),true);
      }
      if (!actions.edit?.includes(n)) {
        if (!actions.finish) hint(tr("Die Materialdaten sind schreibgeschützt.","Material details are read-only."));
        return;
      }
      const wrap = add(body,"label",tr("Material und Farbe","Material and color"));
      const select = add(wrap,"select");
      select.add(new Option(tr("Material wählen","Choose material"),""));
      for (const value of control.materials) select.add(new Option(value,value));
      select.value = control.materials.includes(material) ? material : "";
      const palette = add(body,"div");
      palette.className = "palette";
      const choices = ["f6f5ee","969da5","292a30","9f633a","e83948","ff8c26","ffda37","3eb878",
        "14aabc","3274de","8652d6","ec68a0"];
      const swatches = choices.map(hex => {
        const b = add(palette,"button");
        b.type = "button";
        b.style.setProperty("--swatch","#"+hex);
        b.title=filamentColor(hex.match(/../g).map(v=>parseInt(v,16)),tr)+" · #"+hex.toUpperCase();
        b.setAttribute("aria-label",b.title);
        b.onclick = () => { picker.value = "#"+hex; update(); };
        return b;
      });
      const custom = add(body,"label",tr("Eigene Farbe","Custom color"));
      custom.className = "customColor";
      const picker = add(custom,"input");
      picker.type = "color";
      const code = add(custom,"span");
      const save = button(body,"color",tr("Änderung prüfen","Review changes"),() =>
        review("edit",{slot:n,material,color:rgb},tr("Spule bearbeiten","Edit spool"),
          "Slot "+slot.display_slot+" · "+material+" · "+picker.value.toUpperCase(),
          tr("Ändert die Materialdaten am Drucker. Prüfe danach die lokale Rollenzuordnung.",
             "Changes material details on the printer. Check the local spool assignment afterwards.")),true);
      const update = () => {
        material = select.value;
        rgb = picker.value.slice(1).match(/../g).map(pair => parseInt(pair,16));
        coil.style.setProperty("--filament",picker.value);
        desc.firstChild.textContent = material || tr("Spule","Spool");
        code.textContent = filamentColor(rgb,tr)+" · "+picker.value.toUpperCase();
        swatches.forEach((b,i) => b.setAttribute("aria-pressed",String("#"+choices[i] === picker.value)));
        save.disabled = !material || (material === slot.material_type && String(rgb) === String(slot.color));
      };
      picker.value = rgb ? "#"+rgb.map(v => v.toString(16).padStart(2,"0")).join("") : "#969da5";
      picker.oninput = select.onchange = update;
      update();
    };
    form();
  }

  // Embed the same views in the sidebar without opening a blocking dialog.
  mountWorkspace(action, onInventoryChange=null) {
    const tr = (de,en) => label(this.source,de,en);
    const state = this.source.states[this.config.entity];
    if (!state?.attributes?.anyprinthub || (action !== "history" && !this.source.user?.is_admin)) return;
    this.workspace = action;
    this.setAttribute("data-workspace",action);
    const a = state.attributes;
    if (action === "files") this.fileView(tr);
    if (action === "reel" && a.device_profile?.technology === "fdm") this.spoolView(tr,null,onInventoryChange);
    if (action === "history") this.historyView(tr,jobLabels(tr),new Intl.NumberFormat(this.source.language,{maximumFractionDigits:2}));
    if (action === "native" && a.native_camera?.revision && state.state === "online")
      this.nativeView(tr,a.device_profile,a.native_camera);
  }

  dismiss() {
    const modal = this.modal;
    if (!modal) return;
    clearTimeout(this.refreshHistory);
    this.modal = null;
    this.stream = null;
    document.removeEventListener("visibilitychange", this.visibility);
    modal.onDismiss?.();
    modal.close();
    modal.remove();
    if (this.workspace) {
      if (this.workspace === "native" && this.isConnected) queueMicrotask(() => {
        if (this.isConnected && !this.modal) this.mountWorkspace("native");
      });
      return;
    }
    this.shadowRoot.querySelector(modal.origin || "button." + modal.dataset.action)?.focus({preventScroll:true});
  }

  openView(action, title, tr) {
    this.dismiss();
    const modal = document.createElement("dialog");
    this.modal = modal;
    modal.dataset.action = action;
    modal.setAttribute("aria-label", title);
    const top = add(modal, "header");
    add(top, "strong", title);
    if (action === "live" || action === "native" || action === "zoom") {
      const expand = iconButton(top, "expand", tr("Vollbild", "Full screen"), () => {
        const full = modal.classList.toggle("full");
        expand.setAttribute("aria-pressed", String(full));
        expand.setAttribute("aria-label", full ? tr("Verkleinern", "Exit full screen") : tr("Vollbild", "Full screen"));
        expand.replaceChildren(icon(full ? "shrink" : "expand"));
      });
      expand.setAttribute("aria-pressed", "false");
    }
    const close = iconButton(top, "close", tr("Schließen", "Close"), () => this.dismiss());
    modal.oncancel = event => { event.preventDefault(); this.dismiss(); };
    modal.onclick = event => {
      if (event.target !== modal) return;
      const r = modal.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom)
        this.dismiss();
    };
    this.visibility = () => { if (document.hidden) this.dismiss(); };
    if (!this.workspace || action === "native") document.addEventListener("visibilitychange", this.visibility);
    const body = add(modal,"div");
    body.className = "view";
    this.shadowRoot.append(modal);
    if (this.workspace === action) {
      // Only the outer settings dialog should handle Escape.
      if(this.hasAttribute("data-settings")) modal.open=true;
      else modal.show();
      modal.onkeydown = event => {
        if (event.key === "Escape" && modal.classList.contains("full")) top.querySelector("button.expand").click();
      };
    } else {
      modal.showModal();
      close.focus();
    }
    return body;
  }

  spoolView(tr,focusSlot=null,onInventoryChange=null) {
    const entity_id=this.config.entity;
    const body=this.openView("reel",tr("Spulenverwaltung","Spool manager"),tr);
    body.classList.add("library","inventory");
    const fmt=(n,d=1)=>n.toLocaleString(this.source.language,{maximumFractionDigits:d});
    const grams=n=>fmt(n,2)+" g";
    const cost=n=>n.toLocaleString(this.source.language,{style:"currency",currency:"EUR"});
    const source=s=>s.source==="ace"?"ACE":s.source==="external"?tr("Extern","External"):tr("Intern","Internal");
    const slotName=s=>(s.source==="ace"?(s.box==null?"ACE":"ACE "+(s.box+1)+tr(" · Fach "," · Bay ")+s.local_slot)+" · Slot ":source(s)+" ")+
      s.slot+" · "+s.material+" · "+filamentColor(s.color,tr);
    const identity=r=>"#"+(r.code||r.id.toUpperCase());
    const brand=r=>[r.manufacturer,r.product].filter(Boolean).join(" · ");
    const chip=s=>s.ambiguous?tr("RFID mehrfach gemeldet","Duplicate RFID"):
      s.tagged?tr("RFID erkannt","RFID detected"):tr("Keine RFID gemeldet","No RFID reported");
    const review=s=>s.previous || s.ambiguous || (s.linked && !s.roll);
    const button=(parent,text,click,symbol,cls="")=>{
      const b=add(parent,"button",text);
      b.type="button"; b.className=cls; b.onclick=click;
      if(symbol) b.prepend(icon(symbol));
      return b;
    };
    const reset=()=>{
      const focused=settings && body.contains(this.shadowRoot.activeElement);
      body.replaceChildren();
      body.scrollTop=0;
      if(focused) {
        body.tabIndex=-1;
        body.focus({preventScroll:true});
        body.scrollIntoView({block:"nearest"});
      }
    };
    const coil=(node,s,r)=>{
      const wheel=add(node,"span"); wheel.className="rollWheel";
      if(s.color) wheel.title=filamentColor(s.color,tr)+" · RGB "+s.color.join(", ");
      wheel.style.setProperty("--thread",s.color?"rgb("+s.color.join(",")+")":"#83939f");
      wheel.style.setProperty("--level",(r?100*r.remaining/r.capacity:100)+"%");
      add(wheel,"b",s.slot??"");
    };
    const settings=!!onInventoryChange;
    let data,tab=settings?"stats":"slots",working=false,filter="all";
    const load=async(action="list",payload={})=>{
      if(working || !body.isConnected) return;
      working=true;
      reset();
      add(body,"p",tr("Spulen laden …","Loading spools …")).setAttribute("role","status");
      try {
        const req={type:"anyprinthub/spools",entity_id,action,...payload};
        if(action!=="list") Object.assign(req,{revision:data.revision,confirmed:true});
        data=await this.source.callWS(req);
        if(action!=="list") onInventoryChange?.();
        if(!body.isConnected) return;
        const selected=data.slots.find(s=>s.slot===focusSlot);
        focusSlot=null;
        if(selected) open(selected,data.rolls.find(r=>r.id===selected.roll));
        else overview(action!=="list");
      } catch {
        reset();
        add(body,"p",tr("Bestand geändert oder nicht verfügbar. Bitte erneut laden.","Inventory changed or unavailable. Please reload.")).setAttribute("role","alert");
        button(body,tr("Neu laden","Reload"),()=>load(),"reel");
      } finally {working=false;}
    };
    const back=()=>button(body,"‹ "+tr("Übersicht","Overview"),()=>overview());
    const badge=(parent,r)=>{
      const low=r.remaining<=r.threshold;
      const val=add(parent,"b",(r.estimated?"≈ ":"")+grams(r.remaining));
      val.className=low?"rollLow":"rollMass";
      if(low) add(parent,"small",tr("Wenig Material","Running low")).className="rollLow";
    };
    const overview=(saved=false)=>{
      reset();
      const nav=add(body,"div"); nav.className="fileTabs";
      const tabs=[["slots",settings?tr("Fächer","Slots"):tr("Drucker","Printer"),"ace"],
        ["stock",settings?tr("Rollen","Spools"):tr("Bestand","Inventory"),"reel"],["stats",tr("Verbrauch","Usage"),"pulse"]];
      for(const [k,v,iconName] of settings?tabs.reverse():tabs){
        const b=button(nav,v,()=>{tab=k;overview();},iconName);
        b.setAttribute("aria-pressed",String(k===tab));
      }
      if(saved) add(body,"p",tr("Lokal gespeichert","Saved locally")).setAttribute("role","status");
      if(tab!=="slots" && data.slots.some(review))
        button(body,tr("Rollenwechsel prüfen","Review spool change"),()=>{tab="slots";overview();},"reel","reviewSlots");
      const stock=data.rolls.filter(r=>!r.archived);
      const stored=r=>r.stored??(!r.slot && !r.other);
      const low=r=>r.remaining<=r.threshold;
      const newStock=()=>button(body,tr("Lagerrolle anlegen","Add spare spool"),()=>form(null,null),"plus","primary");
      if(tab==="stats"){
        if(settings) {
          add(body,"h3",tr("Druckverlauf dieses Druckers","This printer’s history"));
          const amount=add(body,"p",tr("Verbrauch wird geladen …","Loading usage …"));
          this.source.callWS({type:"anyprinthub/history",entity_id,statistics:true}).then(({totals})=>{
            if(!amount.isConnected) return;
            amount.replaceChildren();
            if(!totals.weighed) {
              amount.textContent=tr("Noch keine Materialangaben im Verlauf.","No material data in history yet.");
              return;
            }
            add(amount,"b",(totals.estimated?"≈ ":"")+grams(totals.grams));
            amount.append(" · "+totals.weighed+tr(" von "," of ")+totals.count+tr(" Drucken"," prints"));
          }).catch(()=>{amount.textContent=tr("Verlauf nicht verfügbar.","History unavailable.");});
        }
        add(body,"h3",tr("Alle Drucker dieses Kontos","All printers on this account"));
        if(settings && !data.rolls.length && !data.stats.all.grams) {
          add(body,"p",tr("Noch keine Rollen angelegt. Wähle ein belegtes Fach und gib das Restgewicht ein. Der bisherige Druckverlauf bleibt getrennt.",
            "No spools yet. Select an occupied slot and enter the remaining weight. Existing print history stays separate."));
          button(body,tr("Fach auswählen","Select slot"),()=>{tab="slots";overview();},"reel","primary");
          newStock();
          return;
        }
        for(const [k,title] of [["day",tr("Heute","Today")],["month",tr("Dieser Monat","This month")],["all",tr("Seit Einrichtung","Since setup")]]){
          const s=data.stats[k], row=add(body,"div");row.className="rollStat";
          add(row,"span",title);
          add(row,"b",(s.estimated?"≈ ":"")+grams(s.grams));
          add(row,"small",s.cost==null?"—":cost(s.cost)+(s.missing?" *":""));
        }
        add(body,"p",tr("Nur gebuchte Mengen zum damaligen Rollenpreis. ≈ enthält Slicer-Schätzungen.","Booked usage at the spool price at booking. ≈ includes slicer estimates."));
        if(data.stats.all.missing) add(body,"small",tr("* Rollen ohne Preis fehlen in den Kosten.","* Cost excludes unpriced spools."));
        if(data.rolls.some(r=>r.used>0)){
          const chart=add(body,"section");chart.className="usageChart";
          add(chart,"h4",tr("Gebuchter Verbrauch","Booked usage"));
          const by=add(chart,"select");by.setAttribute("aria-label",tr("Gruppieren nach","Group by"));
          for(const [k,text] of [["manufacturer",tr("Hersteller","Manufacturer")],["material","Material"],
            ["color",tr("Farbe","Color")],["id",tr("Rolle","Spool")]])by.add(new Option(text,k));
          const bars=add(chart,"div");
          const plot=()=>{
            bars.replaceChildren();
            const groups=new Map();
            for(const r of data.rolls){
              if(!(r.used>0))continue;
              const key=by.value==="color"?r.color?.join(","):r[by.value]?.trim();
              const group=groups.get(key)||{label:by.value==="color"?filamentColor(r.color,tr):
                by.value==="id"?r.name:key||tr("Ohne Angabe","Unspecified"),weight:0,approx:false,rgb:r.color};
              group.weight+=r.used;group.approx||=r.used_estimated;
              groups.set(key,group);
            }
            const sorted=[...groups.values()].sort((a,b)=>b.weight-a.weight);
            for(const g of sorted){
              const row=add(bars,"div");row.className="usageBar";
              add(row,"span",g.label);add(row,"b",(g.approx?"≈ ":"")+grams(g.weight));
              const line=add(row,"div"), bar=add(line,"i");
              bar.style.width=(100*g.weight/sorted[0].weight)+"%";
              if(by.value==="color"&&g.rgb){
                bar.style.backgroundColor="rgb("+g.rgb.join(",")+")";
                row.title="RGB "+g.rgb.join(", ");
              }
            }
          };
          by.onchange=plot;plot();
          add(chart,"small",tr("Seit Einrichtung · nach aktuellem Rollenprofil, inklusive Archiv.",
            "Since setup · grouped by current spool profile, including archived spools."));
        }
        const shopping=add(body,"details");shopping.className="shopping";
        const need=stock.filter(low);
        add(shopping,"summary",tr("Einkaufsliste","Shopping list")+" · "+need.length);
        if(!need.length)add(shopping,"p",tr("Alle Rollen über der Warnschwelle.","All spools above threshold."));
        for(const r of need){
          const spare=stock.filter(s=>s!==r && stored(s) && !low(s) && s.material===r.material && r.color && String(s.color)===String(r.color));
          const item=add(shopping,"div");
          add(item,"b",r.name+" · "+grams(r.remaining));
          add(item,"small",[r.manufacturer,r.material,filamentColor(r.color,tr)].filter(Boolean).join(" · "));
          add(item,"small",spare.length?tr("Passend im Lager","Matching stock")+" · "+spare.length:
            tr("Nachkaufen prüfen","Consider restocking"));
        }
        add(body,"h4",tr("Aktueller Bestand","Current stock"));
        for(const [id,title,items] of [["stored",tr("Im Lager","In stock"),stock.filter(stored)],
            ["all",tr("Alle Rollen","All spools"),stock],["low",tr("Wenig Material","Running low"),stock.filter(low)]]){
          const btn=button(body,"",()=>{tab="stock";filter=id;overview();},id==="low"?"info":"reel","stockLine");
          add(btn,"span",title+" ("+items.length+")");
          add(btn,"b",grams(items.reduce((sum,r)=>sum+r.remaining,0)));
          if(id==="low" && items.length) btn.classList.add("rollLow");
        }
        newStock();
        return;
      }
      const show=(s,r)=>{
        const row=button(body,"",()=>open(s,r),null,"rollRow");
        coil(row,s||r,r);
        const info=add(row,"span");
        add(info,"b",tab==="slots"?slotName(s):r.name);
        if(r && brand(r)) add(info,"small",brand(r));
        if(r) add(info,"small",(s?r.name:r.material)+" · "+identity(r));
        else add(info,"small",review(s)?tr("Zuordnung prüfen","Check assignment"):tr("Rolle zuordnen","Assign spool")).className=review(s)?"rollLow":"rollMass";
        if(s) add(info,"small",chip(s));
        if(tab==="stock") add(info,"small",r.other?tr("Anderer Drucker","Other printer"):
          stored(r)?tr("Im Lager","In stock"):r.slot?"Slot "+r.slot:tr("Zuordnung prüfen","Check assignment"));
        if(r) {
          if(Number.isFinite(r.used)) add(info,"small",tr("Verbraucht ","Used ")+(r.used_estimated?"≈ ":"")+grams(r.used));
          const right=add(row,"span"); badge(right,r);
          if(Number.isFinite(r.used)) add(right,"small",tr("Übrig","Left"));
        } else row.append(icon("plus"));
      };
      if(tab==="slots"){
        const printer=this.source.states[entity_id]?.attributes;
        if(!settings) add(body,"h3",printer?.friendly_name || printer?.device_profile?.model || tr("Drucker","Printer"));
        if(data.busy) add(body,"p",tr("Zuordnung während eines Drucks gesperrt.","Assignments locked while printing."));
        if(data.last==="manual") add(body,"p",tr("Letzter Druck ohne automatische Buchung. Verbrauch bei Bedarf an der Rolle nachtragen.","Last print not booked automatically. Record usage on the spool if needed."));
        if(!data.slots.length) add(body,"p",tr("Keine belegten Slots mit Materialangabe.","No occupied slots with material information."));
        for(const s of data.slots) show(s,data.rolls.find(r=>r.id===s.roll));
        if(data.slots.some(s=>!s.tagged)) add(body,"p",tr("Ohne eindeutige Chip-ID bei jedem Rollenwechsel die Zuordnung prüfen.","Check assignments on every spool change when no unique tag is available."));
      } else {
        const list=stock;
        newStock();
        if(!list.length) {
          add(body,"p",settings?tr("Noch keine aktiven Rollen. Lege eine Rolle an einem belegten Fach an.","No active spools. Create a spool for an occupied slot."):
            tr("Lege im Tab „Drucker“ eine Rolle an einem belegten Slot an.","Create a spool on an occupied slot in the Printer tab."));
          if(settings) button(body,tr("Fach auswählen","Select slot"),()=>{tab="slots";overview();},"reel","primary");
        }
        if(list.length) {
          const picker=add(body,"div");picker.className="stockFilter";
          for(const [key,text] of [["all",tr("Alle","All")],["stored",tr("Lager","Stock")],["low",tr("Knapp","Low")]]){
            const b=button(picker,text+" · "+list.filter(r=>key==="all" || (key==="stored"?stored(r):low(r))).length,
              ()=>{filter=key;overview();});
            b.setAttribute("aria-pressed",String(key===filter));
          }
          const search=add(body,"input");
          search.type="search";
          search.className="rollSearch";
          search.placeholder=tr("Rolle oder Hersteller suchen","Find spool or brand");
          search.setAttribute("aria-label",search.placeholder);
          const rows=list.map(r=>{show(null,r);return body.lastElementChild;});
          const empty=add(body,"p",tr("Keine passenden Rollen.","No matching spools."));
          search.oninput=()=>{
            rows.forEach((row,i)=>{
            const r=list[i];
            row.hidden=(filter==="low" && !low(r)) || (filter==="stored" && !stored(r)) ||
              ![r.name,brand(r),r.material,filamentColor(r.color,tr),identity(r),"#"+r.id].join(" ").toLowerCase().includes(search.value.trim().toLowerCase());
            });
            empty.hidden=rows.some(row=>!row.hidden);
          };
          search.oninput();
        }
        const archived=data.rolls.filter(r=>r.archived);
        if(archived.length){
          const details=add(body,"details");
          add(details,"summary",tr("Archiv","Archive")+" · "+archived.length);
          for(const r of archived) showInto(details,r);
        }
      }
    };
    const showInto=(node,r)=>button(node,r.name+" · "+identity(r)+" · "+grams(r.remaining)+" · "+tr("Wiederherstellen","Restore"),()=>load("restore",{roll:r.id}),"reel");
    const confirm=(title,details,action,payload)=>{
      reset();back();add(body,"h3",title);add(body,"p",details);
      button(body,tr("Bestätigen","Confirm"),()=>load(action,payload),"yes","primary");
    };
    const open=(s,r)=>{
      reset();back();
      const heading=add(body,"section");heading.className="fileHeader";
      coil(heading,s||r,r);
      const text=add(heading,"div");
      add(text,"b",r?r.name:slotName(s));
      if(r && brand(r)) add(text,"small",brand(r));
      if(r) add(text,"small",r.material+" · "+filamentColor(r.color,tr)+" · "+identity(r));
      add(text,"small",s?chip(s):r.tagged?tr("RFID verknüpft","RFID linked"):tr("Ohne RFID-Verknüpfung","No RFID link"));
      if(s && review(s)){
        const note=add(body,"p");note.className="rollNotice";
        if(s.ambiguous){
          note.textContent=tr("Dieselbe RFID wird in mehreren Fächern gemeldet. Prüfe die Rollen. Bis die Kennung eindeutig ist, bleibt die Zuordnung gesperrt.",
            "Several slots report the same RFID. Check the spools. Assignment is locked until the tag is unique.");
          return;
        }
        const previous=data.rolls.find(a=>a.id===s.previous);
        if(previous) add(note,"b",tr("Bisher ","Previously ")+previous.name+" · "+identity(previous));
        add(note,"small",tr("Die Fachmeldung hat sich geändert. Prüfe die eingelegte Rolle. Bis zur Zuordnung wird hier kein Verbrauch gebucht.",
          "The slot report changed. Check the installed spool. Usage is on hold until assignment."));
        const linked=data.rolls.find(a=>a.id===s.linked);
        if(linked) add(note,"small",tr("RFID gehört zu ","RFID belongs to ")+linked.name+" · "+identity(linked)+
          (linked.archived?tr(" · Im Archiv wiederherstellen"," · Restore from archive"):tr(" · Bei abweichendem Material das Druckerprofil prüfen."," · Check the printer profile if materials differ.")));
      }
      if(r){
        if(r.diameter || r.tare!=null) add(text,"small",[r.diameter?fmt(r.diameter,3)+" mm":"",
          r.tare!=null?tr("Leerrolle ","Empty spool ")+grams(r.tare):""].filter(Boolean).join(" · "));
        const bar=add(body,"progress");bar.max=r.capacity;bar.value=r.remaining;
        bar.setAttribute("aria-label",tr("Restgewicht","Remaining weight"));
        badge(body,r);
        add(body,"small",tr("von ","of ")+grams(r.capacity)+(r.price!=null?" · "+cost(r.price)+"/kg":""));
        if(Number.isFinite(r.used)) {
          const facts=add(body,"div");
          facts.className="rollFacts booked";
          for(const [name,value] of [[tr("Verbraucht","Used"),(r.used_estimated?"≈ ":"")+grams(r.used)],
              [tr("Warnung ab","Low at"),grams(r.threshold)]]) {
            const fact=add(facts,"div");add(fact,"small",name);add(fact,"b",value);
          }
        }
        const location=s||data.slots.find(a=>a.roll===r.id);
        if(location) add(body,"small",slotName(location));
        if(r.reported_material && r.material.toLowerCase()!==r.reported_material.toLowerCase())
          add(body,"small",tr("Drucker meldet ","Printer reports ")+r.reported_material+tr(". Automatische Buchung nur bei passendem Material.",". Automatic booking requires compatible materials.")).className="rollLow";
        if(r.locked){add(body,"p",tr("Rolle während des Drucks gesperrt.","Spool locked during printing."));return;}
        button(body,tr("Rolle bearbeiten","Edit spool"),()=>form(s,r),"reel");
        if(r.remaining>0) button(body,tr("Verbrauch nachtragen","Record usage"),()=>form(s,r,true),"no");
        if(r.slot || r.other || r.tagged) button(body,tr("Zuordnung lösen","Unassign"),()=>confirm(tr("Zuordnung lösen?","Unassign spool?"),
          tr("Gewicht und Preis bleiben erhalten. Die Chip-Verknüpfung wird gelöst.","Weight and price are retained. The tag is unlinked."),"detach",{roll:r.id}));
        if(!s) button(body,tr("Archivieren","Archive"),()=>confirm(tr("Rolle archivieren?","Archive spool?"),r.name,"archive",{roll:r.id}));
      }
      if(!s || data.busy) return;
      add(body,"h4",r?tr("Rolle wechseln","Change spool"):tr("Spule auswählen","Choose a spool"));
      const rank=a=>(a.remaining<=a.threshold?4:0)+(s.color && String(s.color)===String(a.color)?0:2)+(a.slot||a.other?1:0);
      const candidates=data.rolls.filter(a=>!a.archived && !a.locked && [a.material,a.reported_material].includes(s.material) && a.id!==s.roll &&
        (s.linked?s.linked===a.id:!a.tagged)).sort((a,b)=>rank(a)-rank(b)||b.remaining-a.remaining);
      for(const other of candidates){
        const b=button(body,"",()=>confirm(tr("Rolle zuordnen?","Assign spool?"),(r?r.name+" ("+grams(r.remaining)+") → ":"")+other.name+" "+identity(other)+" ("+grams(other.remaining)+") · "+slotName(s)+" · "+
          tr("Nur nach dem physischen Wechsel bestätigen. Die Restmengen bleiben erhalten.","Confirm only after physically changing the spool. Balances are preserved.")+" "+
          tr("Die neue Zuordnung ersetzt die bisherige. Dein Rollenprofil bleibt erhalten.","This replaces previous assignments. Your spool profile is retained."),"assign",{roll:other.id,slot:s.slot}),null,"rollRow");
        coil(b,other,other);
        const info=add(b,"span");
        add(info,"b",other.name);
        if(brand(other)) add(info,"small",brand(other));
        add(info,"small",other.material+" · "+filamentColor(other.color,tr)+" · "+identity(other));
        if(other.other || other.slot) add(info,"small",other.other?tr("Anderer Drucker","Other printer"):"Slot "+other.slot);
        if(rank(other)===0 && other.material===s.material) add(info,"small",tr("Material und Farbe passen","Material and color match")).className="rollMass";
        badge(b,other);
      }
      if(!s.linked && (!s.tagged || !r)) button(body,tr("Neue Rolle anlegen","New spool"),()=>form(s,null),"plus","primary");
    };
    const form=(s,r,usage=false)=>{
      const warehouse=!s && !r;
      reset();button(body,"‹ "+tr("Zurück","Back"),()=>warehouse?overview():open(s,r));
      add(body,"h3",usage?tr("Verbrauch nachtragen","Record usage"):r?tr("Rolle bearbeiten","Edit spool"):warehouse?tr("Neue Lagerrolle","New spare spool"):slotName(s));
      const f=add(body,"form");
      f.className="rollForm";
      let group=f;
      const section=title=>{
        add(f,"h4",title);
        group=add(f,"div");group.className="rollFields";
      };
      const field=(k,title,value,max=100000,type="number")=>{
        const l=add(group,"label",title), n=add(l,"input");
        n.name=k;n.type=type;n.value=value??"";
        n.required=!["price","manufacturer","product","code","tare","color"].includes(k);
        if(type==="text"){
          n.maxLength=k==="code"?32:48;
          if(n.required) n.pattern=".*\\S.*";
        }else if(type==="number"){
          n.min=k==="grams"||k==="capacity"?"0.001":"0";n.max=max;n.step="0.001";
        }
        return n;
      };
      const suggest=(input,values)=>{
        const list=add(f,"datalist");list.id="roll-"+input.name;
        input.setAttribute("list",list.id);
        for(const v of new Set(values.filter(Boolean))) add(list,"option").value=v;
      };
      if(usage){
        add(f,"p",r.name+" · "+grams(r.remaining));
        field("grams",tr("Verbraucht (g)","Used (g)"),"",r.remaining);
        add(f,"small",tr("Wird vom Bestand abgezogen und im Verbrauch erfasst.","Deducts stock and adds to usage."));
      }else{
        const origin=r||s||{material:"PLA",color:null};
        const preview=add(f,"div");preview.className="fileHeader rollPreview";
        coil(preview,origin,r);
        const caption=add(preview,"div"), summary=add(caption,"b");
        add(caption,"small",r?(r.tagged?tr("RFID verknüpft","RFID linked"):tr("Ohne RFID-Verknüpfung","No RFID link")):warehouse?tr("Im Lager · ohne Fach","In stock · no slot"):chip(s));
        section(tr("Rollenprofil","Spool profile"));
        field("name",tr("Name","Name"),r?.name??origin.material+" · "+(data.rolls.length+1),48,"text");
        const code=field("code",tr("Rollen-ID","Spool ID"),r?.code,32,"text");
        code.placeholder=r?r.id.toUpperCase():tr("Automatisch","Automatic");
        code.oninput=()=>{
          const v=code.value.trim().toLowerCase();
          const used=v && data.rolls.some(a=>a.id!==r?.id && [a.id,(a.code||"").toLowerCase()].includes(v));
          code.setCustomValidity(used?tr("Diese ID ist schon vergeben. Prüfe auch das Archiv.","This ID is in use. Check archived spools too."):
            v && !/^[a-z0-9][a-z0-9._-]{0,31}$/.test(v)?tr("Beginne mit einer Zahl oder einem Buchstaben (A–Z). Erlaubt sind außerdem Punkt, Bindestrich und Unterstrich.",
              "Start with a letter (A–Z) or digit. Periods, hyphens and underscores are also allowed."):"");
        };
        const maker=field("manufacturer",tr("Hersteller","Manufacturer"),r?.manufacturer,48,"text");
        maker.placeholder=tr("Freie Eingabe","Select or type");
        suggest(maker,[...data.rolls.map(a=>a.manufacturer),"Anycubic","eSUN","SUNLU","Polymaker","ELEGOO","Bambu Lab","Prusament","Overture"]);
        const product=field("product",tr("Produkt","Product"),r?.product,48,"text");
        product.placeholder=tr("z. B. Rapid PLA+","e.g. Rapid PLA+");
        suggest(product,data.rolls.map(a=>a.product));
        const material=field("material",tr("Material","Material"),origin.material,48,"text");
        suggest(material,[...data.slots.map(a=>a.material),...data.rolls.map(a=>a.material),"PLA","PLA+","PETG","ABS","ASA","TPU","PA","PC"]);
        const color=field("color",tr("Farbe","Color"),origin.color?"#"+origin.color.map(v=>v.toString(16).padStart(2,"0")).join(""):"#83939f",0,"color");
        const rgb=()=>color.value.slice(1).match(/../g).map(v=>parseInt(v,16));
        const redraw=()=>{
          summary.textContent=material.value+" · "+filamentColor(origin.color||color.dataset.chosen?rgb():null,tr);
          preview.firstChild.style.setProperty("--thread",color.value);
        };
        material.oninput=redraw;
        color.oninput=color.onchange=()=>{color.dataset.chosen="1";redraw();};
        redraw();
        field("diameter",tr("Durchmesser (mm)","Diameter (mm)"),r?.diameter??1.75,4).min="1";
        field("tare",tr("Leerrolle (g)","Empty spool (g)"),r?.tare,10000).placeholder=tr("Optional","Optional");
        add(f,"small",tr("Nur für deinen Bestand. Das Druckerprofil bleibt unverändert.","For your inventory only. The printer profile stays unchanged."));
        section(tr("Bestand & Kosten","Stock & cost"));
        const full=field("capacity",tr("Startgewicht (g)","Starting weight (g)"),r?.capacity??1000);
        const left=field("remaining",tr("Restgewicht (g)","Remaining (g)"),r?.remaining??1000,full.value);
        const low=field("threshold",tr("Warnung ab (g)","Low at (g)"),r?.threshold??100,full.value);
        field("price",tr("Preis (€/kg)","Price (€/kg)"),r?.price,10000).placeholder=tr("Optional","Optional");
        let untouched=!r;
        left.oninput=()=>{untouched=false;left.dataset.weighed="yes";};
        full.oninput=()=>{left.max=low.max=full.value;if(untouched) left.value=full.value;};
        add(f,"small",tr("Nur Filament, ohne Leerrolle. Eine Gewichtskorrektur zählt nicht als Verbrauch.","Filament only, excluding the empty spool. Corrections do not count as usage."));
        const weigh=add(f,"details");
        const toggle=add(weigh,"summary",tr("Restgewicht mit Waage ermitteln","Calculate remaining weight with scales"));
        toggle.prepend(icon("reel"));
        group=add(weigh,"div");group.className="rollFields";
        const gross=field("",tr("Mit Rolle (g)","With spool (g)"),"",110000);
        gross.required=false;
        button(group,tr("Übernehmen","Apply"),()=>{
          const tare=f.elements.tare;
          if(!tare.value || !tare.checkValidity()){
            tare.focus();
            tare.setCustomValidity(tr("Gib das Gewicht der Leerrolle ein.","Enter the empty spool weight."));
            tare.reportValidity();tare.setCustomValidity("");return;
          }
          const net=Number((gross.valueAsNumber-tare.valueAsNumber).toFixed(3));
          if(!gross.checkValidity() || !(net>=0 && net<=full.valueAsNumber)){
            gross.setCustomValidity(tr("Prüfe Gesamt-, Leer- und Startgewicht.","Check gross, empty and starting weight."));
            gross.reportValidity();gross.setCustomValidity("");return;
          }
          left.value=net;left.oninput();
          gross.value="";weigh.open=false;left.focus();
        },"yes","weighApply");
      }
      const save=button(f,usage?tr("Verbrauch buchen","Record usage"):tr("Lokal speichern","Save locally"),null,"yes","primary");
      save.type="submit";
      f.onsubmit=e=>{
        e.preventDefault();
        const values=Object.fromEntries(new FormData(f));
        for(const k in values){
          const input=f.elements.namedItem(k);
          if(input.type==="number") values[k]=input.value===""?null:input.valueAsNumber;
          else if(input.type==="color"){
            if(input.dataset.chosen || (r||s)?.color) values[k]=input.value.slice(1).match(/../g).map(v=>parseInt(v,16));
            else delete values[k];
          }else values[k]=values[k].trim();
        }
        if(warehouse){tab="stock";filter="stored";load("stock",values);return;}
        if(r) values.roll=r.id; else values.slot=s.slot;
        if(r && !usage && f.elements.remaining.dataset.weighed) values.weighed=true;
        if(!r && (s.roll || review(s))) {
          confirm(tr("Neue Rolle zuordnen?","Assign new spool?"),values.name+" · "+slotName(s)+" · "+
            tr("Der bisherige Bestand bleibt erhalten. Künftiger Verbrauch wird der neuen Rolle zugeordnet.","Existing stock is retained. Future usage goes to the new spool."),"create",values);
        }else load(usage?"consume":r?"edit":"create",values);
      };
    };
    load();
  }

  fileView(tr) {
    const entity_id = this.config.entity;
    const body = this.openView("files",tr("Dateien","Files"),tr);
    body.classList.add("library");
    const names = {cloud:"Cloud",local:tr("Drucker","Printer"),usb:"USB"};
    const titles = {auto_leveling:tr("Nivellierung","Auto leveling"),flow_calibration:tr("Flusskalibrierung","Flow calibration"),
      vibration_compensation:tr("Vibrationskompensation","Vibration compensation"),ai_detect:tr("KI-Erkennung","AI detection"),
      camera_timelapse:tr("Zeitraffer","Time lapse")};
    const request = (action,data={}) => this.source.callWS({type:"anyprinthub/files",entity_id,action,...data});
    const button = (parent,text,click,symbol,cls="") => {
      const b = add(parent,"button",text);
      b.type="button"; b.className=cls; b.onclick=click;
      if (symbol) b.prepend(icon(symbol));
      return b;
    };
    let clearPaths;
    const reset = () => { clearPaths?.(); clearPaths=null; body.replaceChildren(); body.scrollTop=0; };
    const run = async (action,data,done) => {
      reset();
      const p=add(body,"p",tr("Wird geladen …","Loading …"));
      p.setAttribute("role","status");
      try {
        const result=await request(action,data);
        if (p.isConnected) { reset(); done(result); }
      } catch(error) {
        if (!p.isConnected) return;
        p.textContent = error?.code==="indexing" ? tr("Datei gespeichert, kein Druck gestartet. Prüfe Projekt und Material in der Cloud. Nicht erneut hochladen.","File saved, print not started. Check the project and material in the cloud. Do not upload again.") :
          action==="verify" ? tr("Ordner nicht eindeutig bestätigt. Öffne das Laufwerk erneut.","Folder could not be verified. Reopen the drive.") :
          action==="delete" ? tr("Löschen unbestätigt. Lade die Dateiliste neu.","Deletion unconfirmed. Reload the file list.") :
          action==="start" ? tr("Start unbestätigt. Prüfe den Drucker, bevor du es erneut versuchst.","Start unconfirmed. Check the printer before trying again.") :
          error?.code==="unauthorized" ? tr("Für die Kontodateien sind Administratorrechte nötig.","Account files require administrator access.") :
          action==="directory" ? tr("Keine passende Ordnerantwort. Prüfe MQTT und das Laufwerk.","No matching directory response. Check MQTT and the drive.") :
          tr("Daten nicht verfügbar oder geändert. Lade die Dateiliste neu.","Unavailable or changed data. Reload the file list.");
        if (source==="upload") {button(body,tr("Zur Cloud","Back to cloud"),backCloud,"cloud");return;}
        if (action!=="start" && error?.code!=="unauthorized") {
          if(action==="directory") button(body,tr("Ordner erneut anfordern","Retry directory"),()=>run(action,data,done),"refill");
          if(action==="cloud") { listing={items:[],path:"/"}; tabs(); }
          else button(body,tr("Zur Cloud","Back to cloud"),cloud,"cloud");
        }
      }
    };
    const format = size => {
      if (size==null) return "";
      const i=Math.min(4,Math.floor(Math.log(Math.max(1,size))/Math.log(1024)));
      return (size/1024**i).toLocaleString(this.source.language,{maximumFractionDigits:1})+" "+["B","KiB","MiB","GiB","TiB"][i];
    };
    const date = n => n ? new Date(n*1000).toLocaleDateString(this.source.language) : "";
    const join = parts => parts.filter(Boolean).join(" · ");
    const dot = (parent,rgb) => {
      if (!rgb) return;
      const d=add(parent,"span");
      d.title=filamentColor(rgb,tr)+" · RGB "+rgb.join(", ");
      d.className="chipColor"; d.style.backgroundColor="rgb("+rgb.join(",")+")";
      parent.prepend(d);
    };
    const cache=new Map();
    const picture = async (parent,item,small) => {
      const box=add(parent,"span");
      box.className=small?"fileIcon":"fileHero";
      box.append(icon(item.folder?"files":"cube"));
      if (item.folder || listing?.read_only || item.locked) return;
      try {
        const key=item.key+small;
        if (!cache.has(key)) cache.set(key,request("preview",{key:item.key,small}));
        const {image,paths}=await cache.get(key);
        if (!box.isConnected) return;
        if (paths && !small) {
          box.replaceChildren();
          box.classList.add("objectPreview");
          clearPaths=paths3D(box,paths,tr);
          add(box,"small",tr("3D · Drehen","3D · Rotate"));
          return;
        }
        if (!image) return;
        box.replaceChildren();
        const img=add(box,"img");
        img.alt=""; img.src="data:image/png;base64,"+image;
        if (!small && ["usb","local"].includes(source)) add(box,"small",tr("Vorschau aus dem Verlauf","Preview from history"));
      } catch { /* Optional illustration. */ }
    };
    let source="cloud", listing, search="", sort="date", reverse=true;
    const tabs = () => {
      const nav=add(body,"div"); nav.className="fileTabs";
      for (const [k,v] of Object.entries(names)) {
        const b=button(nav,v,()=>k==="cloud"?cloud():folder(k),k==="local"?"files":k);
        b.setAttribute("aria-pressed",String(source===k));
      }
    };
    let transfer=null;
    const discard=async()=>{
      const tx=transfer;
      if(!tx) return;
      transfer=null;
      tx.controller.abort();
      if(tx.key) await request("abort",{key:tx.key}).catch(()=>{});
    };
    this.modal.onDismiss=()=>{clearPaths?.();void discard();};
    const backCloud=()=>{discard().then(cloud);};
    const meter=(name,text,tx)=>{
      reset();
      add(body,"h3",name);
      const status=add(body,"p",text); status.setAttribute("role","status");
      const bar=add(body,"progress"); bar.max=tx.size;bar.value=0;
      bar.setAttribute("aria-label",text);
      const label=add(body,"small","0 %");
      const cancel=button(body,tr("Abbrechen","Cancel"),async()=>{
        cancel.disabled=true;
        const remote=tx.remote;
        await discard();
        if(!body.isConnected) return;
        reset();
        add(body,"p",remote?tr("Abbruch angefordert. Falls die Übertragung bereits abgeschlossen war, prüfe die Cloud und den Druckstatus.","Cancellation requested. If already complete, check the cloud and print status."):tr("Abgebrochen","Cancelled"));
        button(body,tr("Zur Cloud","Back to cloud"),cloud,"cloud");
      },"close");
      return (sent,phase)=>{
        bar.value=sent;
        label.textContent=Math.floor(sent*100/tx.size)+" % · "+format(sent)+" / "+format(tx.size);
        if(phase==="claiming"||phase==="closed"){
          cancel.disabled=true;
          status.textContent=tr("Übertragung wird abgeschlossen …","Finalizing transfer …");
        }
        if(phase==="analyzing") status.textContent=tr("G-Code wird lokal geprüft …","Analyzing G-code locally …");
      };
    };
    const transferError=async(tx,err)=>{
      if(tx!==transfer || !body.isConnected) return;
      const remote=tx.remote;
      await discard();
      reset();
      add(body,"p",err?.code==="no_space"?tr("Cloud-Speicher reicht nicht aus.","Insufficient cloud storage."):
        remote?tr("Vorgang unbestätigt. Prüfe Cloud und Druckstatus, bevor du es erneut versuchst.","Unconfirmed. Check cloud and printer status before trying again."):
        tr("Datei konnte nicht geprüft werden. Wähle druckfertigen G-Code mit Extrusionsbewegungen.","Cannot analyze file. Choose print-ready G-code with extrusion moves.")).setAttribute("role","alert");
      button(body,tr("Zur Cloud","Back to cloud"),cloud,"cloud");
    };
    const send=async(action,ticket)=>{
      const tx=transfer;
      if(!tx||tx.remote) return;
      tx.remote=true;
      const update=meter(tx.name,action==="save"?tr("In Cloud speichern","Saving to cloud"):tr("Temporär übertragen","Uploading temporarily"),tx);
      let waiting=false;
      const timer=setInterval(async()=>{
        if(waiting || transfer!==tx) return;
        waiting=true;
        try{
          const state=await request("progress",{key:tx.key});
          update(state.sent,state.phase);
        }catch{/* Final result is authoritative. */}
        finally{waiting=false;}
      },500);
      try {
        await request(action,{key:ticket,confirmed:true});
        if(transfer!==tx || !body.isConnected) return;
        transfer=null;
        reset();
        add(body,"h3",action==="save"?tr("In der Cloud gespeichert","Saved to cloud"):tr("Druckauftrag angenommen","Print order accepted"));
        add(body,"p",action==="save"?tx.name:tr("Prüfe den Druckstatus in der Card.","Check print status on the card."));
        button(body,tr("Zur Cloud","Back to cloud"),cloud,"cloud");
      } catch(err){await transferError(tx,err);}
      finally{clearInterval(timer);}
    };
    const saveDialog=(item,detail)=>{
      reset();
      add(body,"h3",tr("In der Cloud speichern?","Save to cloud?"));
      add(body,"b",item.name);
      add(body,"p",format(item.size)+" · "+tr("Die Datei bleibt im Anycubic-Konto. Es wird kein Druck gestartet.","The file stays in your Anycubic account. No print will start."));
      button(body,tr("Jetzt hochladen","Upload now"),()=>send("save",item.key),"upload","primary");
      button(body,tr("Zurück","Back"),()=>prepare(item,detail));
    };
    const previewPlate=(tx,item,plates=item.plates)=>{
      if(transfer!==tx || !body.isConnected) return;
      reset();
      add(body,"h3",tr("3MF-Vorschau","3MF preview"));
      add(body,"b",item.name);
      add(body,"small",tr("Nur lokal in HA · kein Cloud-Upload oder Druck","Local preview in HA · no cloud upload or print"));
      if(plates?.length){
        const label=add(body,"label",tr("Druckplatte","Plate"));
        const select=add(label,"select");
        select.add(new Option(tr("Bitte wählen","Choose a plate"),""));
        plates.forEach((v,i)=>select.add(new Option((i+1)+" · "+v,String(i+1))));
        select.value=String(item.plate||"");
        select.onchange=async()=>{
          if(!select.value) return;
          const plate=Number(select.value);
          select.disabled=true;
          add(body,"p",tr("Druckbahnen werden berechnet …","Reading toolpaths …")).role="status";
          try{
            const next=await request("inspect",{key:tx.key,plate});
            previewPlate(tx,{...next,plate},plates);
          }catch(err){await transferError(tx,err);}
        };
      }else if(plates) add(body,"p",tr("Keine Druckbahnen enthalten. Exportiere das Modell im Slicer als geslicte 3MF-Datei.",
        "No toolpaths found. Export a sliced 3MF from your slicer."));
      if(item.paths){
        const box=add(body,"div");box.className="platePreview";
        clearPaths=paths3D(box,item.paths,tr);
        add(body,"small",tr("Ziehen zum Drehen","Drag to rotate"));
      }else if(item.image){
        const img=add(body,"img");img.alt=tr("Druckplatte","Plate");img.src="data:image/png;base64,"+item.image;
      }
      const facts=[item.target,Number.isFinite(item.grams)?item.grams.toLocaleString(this.source.language)+" g":"",
        item.seconds?Math.ceil(item.seconds/60)+" min":"",...(item.paints||[]).map(p=>p.material)].filter(Boolean);
      if(facts.length) add(body,"p",[...new Set(facts)].join(" · "));
      button(body,tr("Zur Cloud","Back to cloud"),backCloud,"cloud");
    };
    const analyze=async file=>{
      if(!file || transfer) return;
      if(!/\.(?:gcode(?:\.gz)?|3mf)$/i.test(file.name) || !file.size || file.size>104857600) {
        const warning=body.querySelector(".dropHint");
        if(warning) warning.textContent=tr("Nur G-Code, G-Code.gz oder 3MF bis 100 MiB.","Choose G-code, G-code.gz or 3MF up to 100 MiB.");
        return;
      }
      const tx={size:file.size,name:file.name,controller:new AbortController()};
      transfer=tx;
      const update=meter(file.name,tr("An Home Assistant übertragen","Transferring to Home Assistant"),tx);
      try {
        const result=await request("begin",{name:file.name,size:file.size});
        tx.key=result.key;
        if(transfer!==tx){await request("abort",{key:tx.key});return;}
        await this.stageFile(file,tx.key,tx.controller.signal,update);
        update(file.size,"analyzing");
        const item=await request("inspect",{key:tx.key});
        if(item.preview_only){previewPlate(tx,item);return;}
        const detail=await request("detail",{key:tx.key});
        if(transfer===tx && body.isConnected){source="upload";prepare(item,detail);}
      } catch(err){await transferError(tx,err);}
    };
    const dropzone=()=>{
      const input=add(body,"input");
      input.type="file";input.hidden=true;input.accept=".gcode,.gcode.gz,.gz,.3mf";
      input.onchange=()=>analyze(input.files[0]);
      const zone=button(body,"",()=>input.click(),"upload","fileDrop");
      const text=add(zone,"span");
      add(text,"b",tr("G-Code wählen oder hier ablegen","Choose or drop G-code"));
      add(text,"small",tr("Auch 3MF-Vorschau · lokal bis 100 MiB","Includes 3MF preview · local up to 100 MiB")).className="dropHint";
      zone.ondragover=e=>{e.preventDefault();zone.classList.add("drag");};
      zone.ondragleave=()=>zone.classList.remove("drag");
      zone.ondrop=e=>{
        e.preventDefault();zone.classList.remove("drag");
        if(e.dataTransfer.files.length===1) analyze(e.dataTransfer.files[0]);
        else text.querySelector("small").textContent=tr("Bitte eine Datei auswählen.","Choose one file.");
      };
    };
    const remove=item=>run("delete_review",{key:item.key},result=>{
      add(body,"h3",tr("Datei endgültig löschen?","Permanently delete file?"));
      add(body,"b",result.name);
      add(body,"p",join([names[result.source],result.source!=="cloud" && result.path,format(result.size)]));
      add(body,"p",result.source==="cloud"?tr("Die Datei wird aus dem gesamten Anycubic-Konto entfernt.","Removes this file from the entire Anycubic account."):
        tr("Sendet eine Ordnerabfrage und bei Übereinstimmung einen Löschbefehl an den Drucker.","Requests the folder again and sends a delete order if the file matches."));
      const label=add(body,"label",tr("Ich habe Datei und Speicherort geprüft.","I checked the file and storage location."));
      const check=add(label,"input");check.type="checkbox";
      const yes=button(body,tr("Endgültig löschen","Delete permanently"),()=>{
        if(!check.checked || yes.disabled) return;
        yes.disabled=true;
        run("delete",{key:result.ticket,confirmed:true},()=>{
          listing.items=listing.items.filter(x=>x.key!==item.key);
          add(body,"p",tr("Datei gelöscht","File deleted"));
          button(body,tr("Zur Liste","Back to list"),source==="cloud"?cloud:list,"files");
        });
      },"trash","danger");
      yes.disabled=true;
      check.onchange=()=>{yes.disabled=!check.checked;};
      button(body,tr("Abbrechen","Cancel"),list);
    });
    const estimate=(result,detail,replace)=>{
      const quote=result.estimate;
      if(!quote) return;
      const grams=n=>n.toLocaleString(this.source.language,{maximumFractionDigits:2})+" g";
      const eur=n=>n.toLocaleString(this.source.language,{style:"currency",currency:"EUR"});
      const panel=add(body,"section"); panel.className="quote";
      const title=add(panel,"div"); title.className="quoteTop";
      add(title,"b",tr("Materialbedarf","Material needed"));
      add(title,"strong",quote.cost==null?tr("Kosten offen","Cost unknown"):"≈ "+eur(quote.cost));
      for(const row of quote.rows){
        const s=detail.slots.find(x=>x.slot===row.slot);
        const rgb=row.color||s?.color;
        const line=add(panel,"div");line.className="quoteLine";
        const swatch=add(line,"span"); swatch.className="quoteReel";
        swatch.append(icon("reel"));
        if(rgb) {
          swatch.style.color="rgb("+rgb.join(",")+")";
          swatch.title="RGB "+rgb.join(", ");
        }
        const info=add(line,"div");
        add(info,"b","Slot "+row.slot+" · "+(row.material||s?.material||tr("Material offen","Unknown material")));
        const indices=result.slots.flatMap((n,i)=>n===row.slot?[i+1]:[]);
        const group=s?.source==="ace"?"ACE":s?.source==="internal"?tr("Intern","Internal"):tr("Extern","External");
        add(info,"small",join([filamentColor(rgb,tr),group,result.slots.length>1&&tr("Farbe ","Color ")+indices.join(", ")]));
        const values=add(line,"div");values.className="quoteAmount";
        add(values,"b",row.grams==null?"—":grams(row.grams));
        if(quote.rows.length>1) add(values,"small",row.cost!=null?eur(row.cost):"—");
        const after=add(line,"small",row.after==null?tr("Restmenge offen","Remaining amount unknown"):
          row.after<0?tr("Es fehlen ","Short by ")+grams(-row.after):tr("Rest nach Druck ca. ","Approx. left after print ")+grams(row.after));
        after.className="balance"+(row.low?" rollLow":"");
        const alt=row.replacement;
        if(alt){
          const box=add(panel,"div");box.className="replacement";
          const title=add(box,"b",tr("Ersatz für Slot ","Replacement for slot ")+row.slot);
          title.prepend(icon("reel"));
          const info=add(box,"div",join([alt.name,filamentColor(alt.color,tr),(alt.estimated?"≈ ":"")+grams(alt.remaining)]));
          dot(info,alt.color);
          if(!alt.same_color) add(box,"small",tr("Farbabweichung prüfen","Check color match")).className="rollLow";
          if(alt.slot && detail.mapped && detail.slots.some(s=>s.slot===alt.slot))
            button(box,tr("Slot ","Review slot ")+alt.slot+tr(" zur Prüfung übernehmen",""),()=>replace(row.slot,alt.slot),"yes");
          else add(box,"small",tr("Aus dem Bestand · Rolle einsetzen und Zuordnung prüfen.","From stock · Fit the spool and check the assignment."));
        }
      }
      if(quote.rows.length!==1 && quote.grams!=null) add(panel,"b",tr("Gesamt ","Total ")+grams(quote.grams));
      if(quote.cost==null) add(panel,"small",tr("Gewicht oder Rollenpreis fehlt.","Missing weight or spool price."));
    };
    const loaded = result => { listing={...result,source}; search=""; list(); };
    const cloud = () => { source="cloud"; run("cloud",{},loaded); };
    const folder = (where,key,path="/") => {
      const previous=listing.source || "cloud";
      source=where;
      reset(); tabs();
      add(body,"h3",names[source]+" · "+path);
      add(body,"p",tr("Die Ordnerliste wird per Befehl am Drucker angefordert.","Requesting a directory sends a command to the printer."));
      const a=this.source.states[entity_id]?.attributes;
      if (a?.mqtt_status!=="ready" || !a.device_profile?.functions?.includes("file_manager") ||
          (source==="usb" && a.device_profile?.usb===false))
        add(body,"p",tr("MQTT, Dateiverwaltung oder Laufwerk nicht verfügbar.","MQTT, file management or drive unavailable."));
      else button(body,tr("Ordner anfordern","Request folder"),()=>run("directory",{source,key,confirmed:true},loaded),"files","primary");
      button(body,tr("Abbrechen","Cancel"),()=>{source=previous; list();});
    };
    const list = () => {
      reset(); tabs();
      const {items,space,path}=listing;
      if(source==="cloud") dropzone();
      if (source==="cloud" && space?.total_bytes && space.used_bytes!=null) {
        add(body,"p",format(space.used_bytes)+" / "+format(space.total_bytes));
        const bar=add(body,"progress");
        bar.setAttribute("aria-label",tr("Cloud-Speicher","Cloud storage"));
        bar.max=space.total_bytes; bar.value=space.used_bytes;
      } else if (source!=="cloud") {
        add(body,"p",path);
        if(listing.can_verify) {
          add(body,"p",listing.reason==="no_path"?tr(
            "Der Kobra X bestätigt den Pfad nicht. Vergleiche das Stammverzeichnis erneut. Dateien ohne Größe oder Zeitstempel bleiben gesperrt.",
            "Kobra X did not confirm the path. Compare the root folder again. Files without size or timestamp stay locked."):
            tr("Nur Lesen · Der Kobra X vergibt eigene Kennungen. Vergleiche den Ordner erneut, um Dateien freizugeben.",
            "Read only · Kobra X uses its own IDs. Compare the folder again to unlock files."));
          button(body,tr("Ordner prüfen","Verify folder"),()=>run("verify",{confirmed:true},result=>{listing=result;list();}),"refill");
        } else if(listing.read_only) add(body,"p",tr(
          "Nur Lesen · Druckstart und Löschen bleiben gesperrt. ",
          "Read only · Printing and deletion remain locked. ")+(listing.reason==="no_id"?
            tr("Die Antwort enthält keine Auftragskennung.","The reply has no request ID."):
            listing.reason==="no_path"?tr("Der Drucker bestätigt den Ordnerpfad nicht.","The printer did not confirm the folder path."):
            tr("Die Auftragskennung weicht ab.","The request ID does not match.")));
        const locked=listing.items.filter(item=>item.locked).length;
        if(!listing.read_only && locked) add(body,"p",locked+tr(" gesperrt · Größe oder Zeitstempel fehlt."," locked · Missing size or timestamp."));
        add(body,"small",tr("Dateien","Files")+" · "+listing.items.filter(item=>!item.folder).length+
          "   /   "+tr("Ordner","Folders")+" · "+listing.items.filter(item=>item.folder).length);
        if(path!=="/") button(body,"↑ "+tr("Eine Ebene höher","Up one level"),()=>folder(source,"parent",path.slice(0,path.lastIndexOf("/"))||"/"));
      }
      const tools=add(body,"div"); tools.className="fileTools";
      const field=add(tools,"input"); field.type="search"; field.value=search;
      field.placeholder=tr("Datei suchen","Find a file"); field.setAttribute("aria-label",field.placeholder);
      const select=add(tools,"select"); select.setAttribute("aria-label",tr("Sortieren","Sort by"));
      for(const [k,v] of Object.entries({date:tr("Datum","Date"),name:tr("Name","Name"),size:tr("Größe","Size")}))
        add(select,"option",v).value=k;
      select.value=sort;
      const dir=button(tools,reverse?"↓":"↑",()=>{reverse=!reverse; dir.textContent=reverse?"↓":"↑"; draw();});
      dir.setAttribute("aria-label",tr("Reihenfolge umkehren","Reverse order"));
      const status=add(body,"p"); status.setAttribute("role","status");
      const rows=add(body,"div");
      const draw = () => {
        rows.replaceChildren();
        const visible=items.filter(x=>x.name.toLowerCase().includes(search.trim().toLowerCase()));
        visible.sort((a,b)=>Number(b.folder)-Number(a.folder)||(reverse?-1:1)*(sort==="name"?
          a.name.localeCompare(b.name,undefined,{numeric:true}):(a[sort]||0)-(b[sort]||0)));
        status.textContent=visible.length+" / "+items.length+" "+tr("geladen","loaded")+
          (listing.more?" · "+tr("Weitere verfügbar","More available"):"");
        if (!visible.length) add(rows,"p",search?tr("Keine Treffer","No matches"):tr("Keine Dateien","No files"));
        let shown=0;
        const batch=()=>{
          rows.querySelector(".batch")?.remove();
          for(const item of visible.slice(shown,shown+20)) {
            const b=button(rows,"",()=>item.folder?folder(source,item.key,path.replace(/\/$/,"")+"/"+item.name):
              run("detail",{key:item.key},detail=>prepare(item,detail)),null,"fileRow");
            if((listing.read_only || item.locked) && !item.folder)b.disabled=true;
            picture(b,item,true);
            const text=add(b,"span");
            add(text,"b",item.name);
            add(text,"small",join([item.folder?tr("Ordner","Folder"):format(item.size),date(item.date)]));
            if(item.locked) add(text,"small",tr("Größe oder Zeitstempel fehlt","Missing size or timestamp"));
            if(!b.disabled)b.append(icon("arrow"));
          }
          shown+=20;
          if(shown<visible.length) button(rows,tr("Mehr anzeigen","Show more"),batch,null,"batch");
        };
        batch();
      };
      field.oninput=()=>{search=field.value;draw();};
      select.onchange=()=>{sort=select.value; reverse=sort!=="name";dir.textContent=reverse?"↓":"↑";draw();};
      draw();
      if(listing.more) button(body,tr("Weitere Cloud-Dateien laden","Load more cloud files"),
        ()=>run("more",{},result=>{listing=result;list();}),"cloud");
    };
    const preflight=(detail,selection=null,estimate=null)=>{
      if(!detail.checks) return;
      const panel=add(body,"section"); panel.className="preflight";
      const head=add(panel,"strong",tr("Druckvorprüfung","Print checks"));
      head.prepend(icon("level"));
      const fact=(key,label,value,state)=>{
        const row=add(panel,"div"); row.className=state;
        row.append(icon(key));
        add(row,"span",label);
        add(row,"b",value);
        row.append(icon(state==="match"?"yes":state==="mismatch"?"close":"info"));
      };
      for(const [key,c] of Object.entries(detail.checks)){
        const nozzle=key==="nozzle";
        const text=x=>!x?"—":nozzle?x.toLocaleString(this.source.language)+" mm":
          plates[x]?tr(...plates[x]):tr("Unbekannt","Unknown");
        const current=text(c.current);
        const info=c.state==="match"?current:c.state==="mismatch"?
          tr("Datei ","File ")+text(c.expected)+" · "+tr("Drucker ","Printer ")+current:
          c.expected?tr("Datei ","File ")+text(c.expected)+tr(" · Drucker prüfen"," · Check printer"):
          c.current?current+tr(" · Datei prüfen"," · Check file"):tr("Manuell prüfen","Check manually");
        fact(nozzle?"nozzle":"bed",nozzle?tr("Düse","Nozzle"):tr("Druckplatte","Build plate"),info,c.state);
      }
      if(!selection) return;
      const variants=selection.flatMap((n,i)=>{
        const slot=detail.slots.find(s=>s.slot===n);
        return slot?.matches?.[i]==="variant"?[detail.paints[i].material+" → "+slot.material]:[];
      });
      const unknown=!detail.paints.length || detail.paints.some(p=>!p.material) || !selection.length;
      fact("reel",tr("Material","Material"),variants.length?[...new Set(variants)].join(", "):
        unknown?tr("Manuell prüfen","Check manually"):tr("Passend","Match"),variants.length||unknown?"unknown":"match");
      const known=estimate?.rows?.length && estimate.rows.every(r=>Number.isFinite(r.after));
      fact("chart",tr("Bestand","Stock"),estimate?.shortage?tr("Zu wenig","Shortage"):known?tr("Ausreichend","Enough"):
        tr("Restmenge prüfen","Check balance"),estimate?.shortage?"mismatch":known?"match":"unknown");
    };
    const prepare = (item,detail,chosen=[],options={}) => {
      reset();
      if(detail.options.includes("auto_leveling")) options.auto_leveling ??= true;
      this.modal.querySelector("header strong").textContent=tr("Dateien","Files");
      const localUpload=source==="upload";
      button(body,"‹ "+tr("Dateien","Files"),localUpload?backCloud:list);
      const hero=add(body,"section"); hero.className="fileHeader";
      picture(hero,item,false);
      const info=add(hero,"div");
      add(info,"b",item.name);
      add(info,"small",join([localUpload?tr("Lokal geprüft","Analyzed locally"):names[source],format(item.size),date(item.date)]));
      if(source==="cloud" && Number.isSafeInteger(detail.file_id))
        add(info,"small",tr("Cloud-Datei-ID ","Cloud file ID ")+detail.file_id);
      const mins=Math.ceil(detail.seconds/60);
      add(info,"p",join([mins && (Math.floor(mins/60)+" h "+mins%60+" min"),detail.material,
        detail.grams && "≈ "+detail.grams.toLocaleString(this.source.language,{maximumFractionDigits:2})+" g",
        detail.meters && detail.meters.toLocaleString(this.source.language)+" m",detail.dimensions && detail.dimensions.map(n=>Number(n.toFixed(1))).join(" × ")+" mm"]));
      if(localUpload) {
        button(body,tr("In Cloud speichern","Save to cloud"),()=>saveDialog(item,detail),"cloud");
        add(body,"h3",tr("Direktdruck","Direct print")+" · "+(detail.model||""));
        add(body,"small",tr("Erst beim Start wird die Datei temporär zu Anycubic übertragen. Der Druckauftrag fordert die automatische Löschung an.","Only starting the print uploads the file temporarily to Anycubic. The print order requests automatic deletion."));
        if(!detail.target) add(body,"p",tr("Kein eindeutiges Modell im G-Code. Prüfe das Slicer-Profil.","No clear model in G-code. Check the slicer profile."));
      } else {
        add(body,"h3",detail.model||tr("Druckvorbereitung","Print preparation"));
      }
      preflight(detail);
      if(detail.reason) {
        const why={hardware:tr("Düse oder Druckplatte passt nicht zur Datei. Bitte das Druckerprofil prüfen.",
          "Nozzle or build plate mismatch. Check the printer profile."),format:tr("Keine druckfertige G-Code-Datei.","Not a print-ready G-code file."),
          model:tr("Druckermodell passt nicht oder ist unklar.","Printer model is incompatible or unknown."),
          slots:tr("Keine passende Spulenbelegung verfügbar.","No suitable filament layout available."),
          metadata:tr("Dateidaten nicht verifizierbar.","File details cannot be verified."),
          busy:tr("Drucker nicht bereit oder nicht unterstützt.","Printer unavailable or unsupported.")};
        add(body,"p",why[detail.reason]);
        if(!localUpload) button(body,tr("Datei löschen","Delete file"),()=>remove(item),"trash","removeFile");
        return;
      }
      const slotName=s=>join([(s.source==="ace"?"ACE":tr("Intern","Internal"))+" "+s.slot,s.material,filamentColor(s.color,tr)]);
      const paints=detail.paints;
      const suggested=detail.suggestions || [];
      if(!chosen.length && suggested.some(Boolean)) chosen=[...suggested];
      const isVariant=()=>chosen.some((n,i)=>detail.slots.find(s=>s.slot===n)?.matches?.[i]==="variant");
      const mapping=add(body,"div");
      let accepted;
      const render = () => {
        mapping.replaceChildren();
        accepted=null;
        if(suggested.some(Boolean)){
          const bar=add(mapping,"div");bar.className="autoMap";
          const suggestedAll=chosen.length===suggested.length && chosen.every((n,i)=>n===suggested[i]);
          const text=add(bar,"span",suggestedAll?tr("Farben vorgeschlagen · Bitte prüfen","Suggested colors · Please review"):
            tr("Eigene Zuordnung","Custom mapping"));
          text.prepend(icon("color"));
          button(bar,suggestedAll?tr("Leeren","Clear"):tr("Automatisch","Auto match"),()=>{
            chosen=suggestedAll?[]:[...suggested];render();validate();
          },suggestedAll?"close":"refill");
        }
        if (!detail.mapped) {
          add(mapping,"p",tr("Einzelspule · Material am Drucker prüfen","Single spool · Check material on printer"));
          return;
        }
        if(!paints.length) add(mapping,"p",tr("Keine Farbliste. Wähle die Spulen in der Reihenfolge des Slicers.","No color list. Select spools in slicer order."));
        const count=paints.length||Math.max(1,chosen.length);
        for(let i=0;i<count;i++){
          const paint=paints[i];
          const title=add(mapping,"h4",join([tr("Farbe ","Color ")+(i+1),paint?.material,paint?.color && filamentColor(paint.color,tr),paint?.grams && paint.grams.toLocaleString(this.source.language,{maximumFractionDigits:2})+" g"]));
          dot(title,paint?.color);
          const choices=add(mapping,"div"); choices.className="spoolChoice";
          for (const s of detail.slots) {
            const b=button(choices,"",()=>{chosen[i]=s.slot;render();validate();});
            const name=add(b,"span");
            add(name,"b",(s.source==="ace"?"ACE":tr("Intern","Internal"))+" "+s.slot+" · "+s.material);
            add(name,"small",filamentColor(s.color,tr));
            b.setAttribute("aria-pressed",String(chosen[i]===s.slot));
            const kind=s.matches?.[i] || (paint?.material && paint.material.toLowerCase()!==s.material.toLowerCase()?"blocked":"exact");
            b.disabled=kind==="blocked";
            if(b.disabled) add(name,"small",tr("Anderes Material","Different material"));
            if(kind==="variant") add(name,"small",tr("Profil prüfen","Check profile")).className="rollLow";
            dot(b,s.color);
            if(Number.isFinite(s.remaining_g)) {
              const need=paints.reduce((sum,p,n)=>sum+((n===i||chosen[n]===s.slot)?p.grams||0:0),0);
              const label=(need>s.remaining_g?"⚠ ":"")+s.remaining_g.toLocaleString(this.source.language)+" g";
              add(name,"small",label).className=need>s.remaining_g||s.low?"rollLow":"";
            }
            if(chosen[i]===s.slot) b.append(icon("yes"));
          }
        }
        if(isVariant()){
          const note=add(mapping,"div");note.className="variantNote";
          const heading=add(note,"b",tr("Anderes Materialprofil","Different material profile"));
          heading.prepend(icon("info"));
          add(note,"p",tr("Temperatur, Durchfluss und Geschwindigkeit bleiben wie in der Datei. Bei ungeeignetem Profil neu slicen.",
            "Temperature, flow and speed stay as sliced. Reslice if the profile is unsuitable."));
          const consent=add(note,"label",tr("Profil für die gewählten Spulen geprüft","Profile checked for the selected spools"));
          accepted=add(consent,"input");accepted.type="checkbox";accepted.onchange=()=>validate();
        }
        if(!paints.length && chosen.length && chosen.at(-1) && count<16)
          button(mapping,tr("Farbe hinzufügen","Add color"),()=>{chosen.push(null); render();validate();},"plus");
        if(!paints.length && count>1) button(mapping,tr("Letzte Farbe entfernen","Remove last color"),()=>{chosen.pop();render();validate();},"no");
      };
      render();
      if(detail.options.length) add(body,"h4",tr("Druckoptionen","Print options"));
      for (const k of detail.options) {
        const label=add(body,"label",titles[k]);
        const input=add(label,"input"); input.type="checkbox"; input.checked=!!options[k];
        input.onchange=()=>{options[k]=input.checked;};
      }
      if(detail.options.includes("flow_calibration")) add(body,"small",tr("Flusskalibrierung je nach Firmware.","Flow calibration depends on firmware."));
      const review = result => {
        this.modal.querySelector("header strong").textContent=tr("Druck prüfen","Review print");
        const meta=add(body,"div");meta.className="printMeta";
        meta.append(icon("cube"));
        const info=add(meta,"div");
        add(info,"b",result.name);
        const printer=printerTitle(this.source.states[entity_id]?.attributes || {});
        add(info,"small",join([result.model,printer!==result.model && printer,
          localUpload?tr("Temporärer Cloud-Upload","Temporary cloud upload"):names[result.source],
          ["local","usb"].includes(result.source) && result.path]));
        preflight(detail,result.slots,result.estimate);
        estimate(result,detail,(from,to)=>prepare(item,detail,chosen.map(n=>n===from?to:n),options));
        if(!result.estimate) for(const [i,n] of result.slots.entries()) {
          const s=detail.slots.find(x=>x.slot===n);
          dot(add(body,"h4",(i+1)+" → "+slotName(s)),s.color);
        }
        const enabled=Object.keys(result.options).filter(k=>result.options[k]);
        const chips=add(body,"div");chips.className="printOptions";
        if(mins) add(chips,"span",Math.floor(mins/60)+" h "+mins%60+" min").prepend(icon("clock"));
        for(const k of enabled) add(chips,"span",titles[k]).prepend(icon("yes"));
        if(!enabled.length) add(chips,"span",tr("Standardoptionen","Default options"));
        if(result.estimate?.shortage){
          add(body,"p",tr("Material reicht nicht. Wähle eine andere Rolle oder korrigiere den Bestand.","Not enough material. Choose another spool or correct the inventory."));
          button(body,tr("Zurück","Back"),()=>prepare(item,detail,chosen,options));
          return;
        }
        const label=add(body,"label",tr("Druckbett frei, Datei und Material für diesen Drucker geprüft.","Build plate clear, file and material checked for this printer."));
        const check=add(label,"input"); check.type="checkbox";
        label.className="safety";
        const start=button(body,tr("Druck jetzt starten","Start print now"),()=>{
          if (!check.checked || start.disabled) return;
          start.disabled=true;
          if(localUpload) {send("start",result.ticket);return;}
          run("start",{key:result.ticket,confirmed:true},()=>add(body,"p",tr("Auftrag angenommen. Prüfe den Druckstatus in der Card.","Order accepted. Check print status on the card.")));
        },"yes","primary");
        start.disabled=true;
        add(body,"small",tr("Bestätigung gilt 60 Sekunden.","Confirmation expires in 60 seconds.")).className="confirmTime";
        check.onchange=()=>{start.disabled=!check.checked;};
        button(body,tr("Zurück","Back"),()=>prepare(item,detail,chosen,options));
      };
      const next=button(body,tr("Zusammenfassung","Review print"),()=>run("review",{key:item.key,slots:chosen,options,...(accepted?.checked?{variants:true}:{})},review),"yes","primary");
      if(!localUpload) button(body,tr("Datei löschen","Delete file"),()=>remove(item),"trash","removeFile");
      const validate=()=>{next.disabled=!!(accepted && !accepted.checked) || detail.mapped && Array.from({length:paints.length||Math.max(1,chosen.length)},(_,i)=>chosen[i]).some(n=>!n);};
      validate();
    };
    cloud();
  }

  async stageFile(file, key, signal, update) {
    for(let offset=0;offset<file.size;){
      const block=file.slice(offset,offset+524288);
      const response=await this.source.fetchWithAuth("/api/anyprinthub/transfer",{method:"POST",
        headers:{"X-Transfer":key,"X-Offset":String(offset),"Content-Type":"application/octet-stream"},
        body:block,signal});
      if(!response.ok || (await response.json()).received!==offset+block.size) throw Error();
      offset+=block.size;
      update(offset);
    }
  }

  nativeView(tr, device, option) {
    const entity_id = this.config.entity;
    const body = this.openView("native", tr("Druckerkamera","Printer camera"), tr);
    const modal = this.modal;
    modal.origin = "button.camera";
    const stage = add(body,"div");
    stage.className = "screen";
    const caption = add(stage,"span");
    const panel = add(body,"section");
    panel.className="cameraControls";
    const line = add(panel,"div");
    line.append(icon("camera"));
    add(line,"b",device.model);
    const status = add(panel,"p");
    status.role = "status";
    const start = iconButton(panel,"play","",() => void begin());
    let control, timer, video, legacy = false;
    const localHTTP = location.protocol === "http:" && !window.isSecureContext &&
      ["Kobra X","Kobra 3"].includes(device.model) && typeof this.source.fetchWithAuth === "function";
    const receiverHint = add(panel,"aside");
    receiverHint.className = "receiverHint";
    receiverHint.setAttribute("aria-live","polite");
    receiverHint.hidden = true;
    const probe = new AbortController();
    let receiver = false;
    const activeView = () => !probe.signal.aborted && this.modal === modal;
    const checkApp = async () => {
      try {
        const reply = await this.source.fetchWithAuth("/api/anyprinthub/camera",
          {signal:probe.signal,cache:"no-store"});
        if (reply.ok) return (await reply.json()).state;
      } catch { /* Never start the camera after a failed check. */ }
      return "unavailable";
    };
    const setup = async install => {
      if (!activeView() || !this.source.user?.is_admin) return;
      start.disabled = true;
      start.hidden = true;
      receiverHint.hidden = false;
      if (!cameraSetup) {
        const job={install,since:performance.now(),step:install?"source":"start",listeners:new Set()};
        cameraSetup=job;
        job.promise=setupCameraApp(this.source,install,(step,percent)=>{
          job.step=step;
          job.percent=percent;
          job.listeners.forEach(update=>update());
        }).finally(()=>{cameraSetup=null;});
      }
      const task=cameraSetup;
      const clear=showCameraProgress(receiverHint,task,tr,probe.signal);
      let failed = false;
      try {
        await task.promise;
      } catch { failed = true; }
      if (!activeView()) return;
      let state = await checkApp();
      for (let i=0; !failed && state!=="ready" && i<80 && activeView(); i++) {
        await new Promise(resolve=>setTimeout(resolve,1500));
        if (activeView()) state = await checkApp();
      }
      clear();
      if (activeView()) showApp(state,state!=="ready");
    };
    const showApp = (state,failed=false) => {
      receiver = state === "ready";
      start.disabled = false;
      receiverHint.replaceChildren();
      if (receiver) {
        add(receiverHint,"b",tr("AnyPrintHub Camera bereit. Das Livebild wird im Heimnetz über HTTP unverschlüsselt übertragen.",
          "AnyPrintHub Camera ready. HTTP video is unencrypted on your LAN."));
        action(tr("Livebild starten","Start live view"),"play");
        return;
      }
      action(tr("Erneut prüfen","Check again"),"refill");
      start.onclick = () => void detectReceiver();
      const canInstall = state === "missing";
      const stopped = state === "stopped";
      const message = failed ? tr("Einrichtung nicht abgeschlossen. Prüfe den App-Status in Home Assistant.",
        "Setup incomplete. Check the app status in Home Assistant.") :
        canInstall ? tr("Livebild über HTTP einrichten","Set up HTTP live view") :
        stopped ? tr("Die Kamera-App ist installiert und gestoppt.","The camera app is installed but stopped.") :
        state==="unsupported" ? tr("Für das Livebild brauchst du HTTPS.","Live view requires HTTPS.") :
        tr("Kamera-App nicht erreichbar. Prüfe den App-Status.","Camera app unavailable. Check its status.");
      add(receiverHint,"b",message);
      if ((canInstall || stopped) && this.source.user?.is_admin) {
        add(receiverHint,"p",canInstall ?
          tr("Home Assistant lädt die App aus dem AnyPrintHub-Projekt auf GitHub und startet sie. Die Kamera bleibt aus.",
            "Home Assistant adds the AnyPrintHub repository from GitHub, installs the app and starts it. The camera stays off.") :
          tr("Starte die App hier. Die Kamera bleibt aus.","Start the app here. The camera stays off."));
        const button = add(receiverHint,"button",canInstall ? tr("Kamera-App installieren","Install camera app") :
          tr("Kamera-App starten","Start camera app"));
        button.type = "button";
        button.className = "setupCamera";
        button.prepend(icon(canInstall?"cube":"play"));
        button.onclick = () => void setup(canInstall);
      }
      if (failed || (!canInstall && !stopped && state!=="unsupported")) {
        const link = add(receiverHint,"a",tr("Apps öffnen","Open apps"));
        link.href="/config/apps";
        link.target="_blank";
        link.rel="noopener noreferrer";
      }
      add(receiverHint,"p",tr("Ohne App kannst du Home Assistant über Nabu Casa oder deine HTTPS-Adresse öffnen und dort das Livebild starten.",
        "Use HTTPS without the app. Open Home Assistant via Nabu Casa or another HTTPS address and start live view there."));
    };
    const detectReceiver = async () => {
      start.disabled = true;
      receiverHint.hidden = false;
      receiverHint.textContent = tr("Kamera-App wird geprüft …","Checking camera app …");
      if (cameraSetup) {
        receiver = false;
        void setup(false);
        return;
      }
      const state = await checkApp();
      if (activeView()) showApp(state);
    };
    const shots=add(panel,"div");
    shots.hidden=true;
    const take=()=>{
      if (!video || video.readyState<2 || !video.videoWidth || stage.dataset.state!=="live" || document.hidden) return;
      const canvas=document.createElement("canvas");
      canvas.width=Math.min(1920,video.videoWidth);
      canvas.height=Math.round(canvas.width*video.videoHeight/video.videoWidth);
      try {
        canvas.getContext("2d").drawImage(video,0,0,canvas.width,canvas.height);
        const link=document.createElement("a");
        link.href=canvas.toDataURL("image/jpeg",.9);
        link.download="anyprinthub.jpg";
        link.click();
      } catch { status.textContent=tr("Foto nicht verfügbar.","Photo unavailable."); }
    };
    const title=tr("Foto speichern","Save photo");
    iconButton(shots,"camera",title,take).append(title);
    const label=add(shots,"label");
    const arm=add(label,"input");
    arm.type="checkbox";
    label.append(tr(" Abschlussfoto bei Druckende lokal speichern · Livebild geöffnet lassen",
      " Save a local photo on completion · keep live view open"));
    let armedJob;
    arm.onchange=()=>{armedJob=arm.checked?option.job:null;};
    const canUse = state => this.modal === modal && this.config.entity === entity_id &&
      this.source.user?.is_admin === true && state?.state === "online" &&
      state.attributes.native_camera?.revision === option.revision;
    modal.onState = state => {
      if (!canUse(state)) { this.dismiss(); return; }
      const a=state.attributes;
      if (arm.checked && armedJob && armedJob===option.job && a.job_state==="finished" &&
          (!a.native_camera.job || a.native_camera.job===armedJob)) {
        arm.checked=false;
        take();
      }
      if (a.native_camera.job!==armedJob || ["cancelled","failed"].includes(a.job_state)) arm.checked=false;
      label.hidden=!a.native_camera.job || !["printing","paused","preheating","leveling"].includes(a.job_state);
      if (dispose && !a.native_camera.job && (a.job_state==="finished" ||
          (!a.job_state && a.last_job_result==="finished" && a.work_state!=="busy"))) {
        if(!completion) {
          dispose.update({...a,job_state:"finished",job_phase:"finished"});
          option=a.native_camera;
          cache=null;
          completion=setTimeout(()=>void poster(),15000);
        }
        return;
      }
      if (option.job !== state.attributes.native_camera.job || completion ||
          (dispose && ["cancelled","failed"].includes(a.job_state)) ||
          (!option.job && (state.attributes.job_state !== this.last?.attributes.job_state ||
            state.attributes.work_state !== this.last?.attributes.work_state))) {
        option = state.attributes.native_camera;
        cache = null;
        if (!control || control.signal.aborted) queueMicrotask(() => { if (this.modal===modal) void poster(); });
      } else dispose?.update(a);
    };
    const stop = () => {
      clearTimeout(timer);
      control?.abort();
      shots.hidden=true;
      arm.checked=false;
      if (video) {
        video.srcObject?.getTracks().forEach(track => track.stop());
        video.srcObject = null;
        video.remove();
        video = null;
      }
    };
    let dispose, cache, reading, completion;
    const request = (action,data) => this.source.callWS({type:"anyprinthub/files",entity_id,action,...data});
    const cleanup = () => {
      clearTimeout(completion);
      completion=null;
      caption.classList.remove("complete");
      dispose?.();
      dispose = null;
      reading?.abort();
      reading = null;
      panel.querySelector(".chooseModel")?.remove();
    };
    const close = () => { if(this.modal === modal) this.dismiss(); };
    const connection = this.source.connection;
    connection?.addEventListener?.("disconnected",close);
    window.addEventListener("pagehide",close);
    modal.onDismiss = () => {
      probe.abort();
      connection?.removeEventListener?.("disconnected",close);
      window.removeEventListener("pagehide",close);
      cleanup();
      stop();
    };
    const poster = async () => {
      cleanup();
      const state = this.source.states[entity_id];
      const notice = option.detected ? tr("Kamera erkannt.","Camera detected.") :
          tr("Kamerastatus unbekannt.","Camera status unknown.");
      status.textContent = notice + " " +
        tr("Start öffnet die Kamera am Drucker über die Cloud.","Start opens the printer camera via the cloud.");
      const active = (option.job || state.attributes.job_state || state.attributes.work_state==="busy") &&
        !["finished","cancelled","failed"].includes(state.attributes.job_state);
      const job = active && this.shadowRoot.querySelector("button.zoom img");
      const picture = job ? job.cloneNode() : active ? icon("cube") : printerArt(device);
      picture.classList.add("poster");
      if (job) picture.onerror = () => picture.replaceWith(icon("cube"));
      stage.replaceChildren(picture,caption);
      caption.textContent = active ? tr("Druckvorschau","Print preview") : tr("Modellansicht","Model preview");
      stage.dataset.state = "idle";
      if (!active || !option.job) return;
      const task = reading = new AbortController();
      const draw = result => {
        if (task.signal.aborted || !result?.paths) return;
        stage.replaceChildren(caption);
        dispose = paths3D(stage,result.paths,tr,{caption,animation:result.animation,
          attributes:this.source.states[entity_id].attributes});
        cache = result;
        const colors=result.animation?.mapped?tr("Slotfarben","Slot colors"):
          Object.keys(result.animation?.colors||{}).length?tr("Dateifarben","File colors"):tr("Standardfarbe","Default color");
        if(!start.classList.contains("refill"))
          status.textContent=colors+" · "+tr("Ziehen zum Drehen. Düsenposition simuliert.","Drag to rotate. Nozzle position simulated.");
      };
      try {
        const result = cache || await request("object",{key:option.job});
        if (result.paths) { draw(result); return; }
      } catch { /* Local file selection remains available. */ }
      if (task.signal.aborted) return;
      const pick = iconButton(panel,"upload",tr("G-Code für 3D-Vorschau auswählen","Choose G-code for 3D preview"),()=>file.click());
      pick.className="chooseModel";
      pick.append(tr("3D aus lokaler Datei","3D from local file"));
      const file = document.createElement("input");
      file.type="file";
      file.accept=".gcode,.gcode.gz,.3mf";
      file.onchange = async () => {
        const source = file.files?.[0];
        if (!source || task.signal.aborted) return;
        file.value = "";
        if (!source.size || source.size>104857600 || !/\.(?:gcode(?:\.gz)?|3mf)$/i.test(source.name) ||
            (state.attributes.job_name && state.attributes.job_name!==source.name)) {
          status.textContent = tr("Gleichnamigen G-Code oder G-Code-3MF mit einer Platte wählen (max. 100 MiB).","Choose matching G-code or single-plate G-code 3MF (up to 100 MiB).");
          return;
        }
        let key;
        pick.disabled = true;
        status.textContent = tr("3D-Vorschau wird lokal in HA erstellt …","Building 3D preview locally in HA …");
        try {
          ({key}=await request("begin",{name:source.name,size:source.size}));
          await this.stageFile(source,key,task.signal,()=>{});
          if (task.signal.aborted) return;
          const result = await request("inspect",{key,preview_job:option.job});
          if (task.signal.aborted) return;
          draw(result);
          pick.remove();
        } catch {
          if (!task.signal.aborted) status.textContent = tr("Keine passenden Druckbahnen gefunden.","No matching toolpaths found.");
        } finally {
          if (key) await request("abort",{key}).catch(()=>{});
          pick.disabled = false;
        }
      };
    };
    const action = (text,key) => {
      start.hidden = false;
      start.classList.toggle("refill",key==="refill");
      if (key !== "stop") start.onclick = () => void begin();
      start.disabled = false;
      start.title = text;
      start.setAttribute("aria-label",text);
      start.replaceChildren(icon(key),text);
    };
    poster();
    action(tr("Livebild starten","Start live view"),"play");
    if (localHTTP && cameraSetup) void setup(false);
    const begin = async () => {
      if (start.disabled || document.hidden || !canUse(this.source.states[entity_id])) return;
      if (localHTTP) {
        await detectReceiver();
        if (probe.signal.aborted || this.modal !== modal || !receiver || document.hidden ||
            !canUse(this.source.states[entity_id])) return;
        receiverHint.hidden=true;
      }
      stop();
      cleanup();
      control = new AbortController();
      const {signal} = control;
      start.disabled = true;
      start.hidden = true;
      modal.querySelector(this.workspace ? "button.expand" : "button.close").focus();
      let step="module", bufferingTimer, receivedFrames=false;
      signal.addEventListener("abort",()=>clearTimeout(bufferingTimer),{once:true});
      const cameraError={
        receiver:tr("Kein Video vom Add-on. Prüfe AnyPrintHub Camera oder öffne HA über HTTPS.",
          "No video from the add-on. Check AnyPrintHub Camera or open HA over HTTPS."),
        insecure:tr("Der Browser blockiert die Videoverbindung. Öffne HA über HTTPS, z. B. über Nabu Casa.",
          "The browser blocked the video connection. Open HA over HTTPS, e.g. via Nabu Casa."),
        module:tr("Videomodul nicht bereit. Prüfe WebRTC und lade die Seite neu.",
          "Video module unavailable. Check WebRTC and reload the page."),
        cloud:tr("Anycubic konnte die Kamerasitzung nicht bereitstellen.","Anycubic could not provide a camera session."),
        join:tr("Der Browser konnte dem Videokanal nicht beitreten.","The browser could not join the video channel."),
        publisher:tr("Videokanal verbunden, aber keine Videospur des Druckers empfangen.",
          "Connected to the channel but no printer video track arrived."),
        subscribe:tr("Die Videospur des Druckers konnte nicht abonniert werden.","Could not subscribe to the printer video track."),
        frames:tr("Videospur verbunden, aber kein Bild empfangen. Prüfe WebRTC und Netzwerk.",
          "Video track connected but no frames received. Check WebRTC and your network."),
        playback:tr("Der Browser konnte das Video nicht wiedergeben.","The browser could not play the video."),
        session:tr("Die Videositzung ist ungültig oder abgelaufen.","Video session invalid or expired."),
        disconnected:tr("Verbindung zum Videokanal verloren.","Video channel disconnected."),
        left:tr("Die Kamera hat den Videokanal verlassen.","The camera left the video channel.")
      };
      const fail = reason => {
        if (signal.aborted) return;
        stop();
        poster();
        const code=typeof reason==="string" && Object.hasOwn(cameraError,reason)?reason:step;
        const attrs=this.source.states[entity_id]?.attributes;
        status.textContent = attrs?.device_profile?.camera===false ?
          tr("Kamera getrennt. Prüfe den Anschluss am Drucker.","Camera disconnected. Check the printer connection.") :
          attrs?.cloud_status && attrs.cloud_status!=="connected" ?
          tr("Cloud getrennt. Prüfe die Verbindung.","Cloud disconnected. Check the connection.") :
          cameraError[code];
        if(!window.isSecureContext && ["module","join","playback"].includes(code))
          status.textContent+=tr(" Versuche HA über HTTPS."," Try HA over HTTPS.");
        action(tr("Erneut verbinden","Reconnect"),"refill");
      };
      const wait = (text,ms) => {
        clearTimeout(timer);
        timer = setTimeout(fail,ms);
        status.textContent = text;
        caption.textContent = tr("Verbinden …","Connecting …");
        stage.dataset.state = "loading";
      };
      const playing = () => {
        if (signal.aborted) return;
        receivedFrames=true;
        clearTimeout(bufferingTimer);
        bufferingTimer=undefined;
        step="frames";
        clearTimeout(timer);
        stage.dataset.state = "live";
        shots.hidden=false;
        label.hidden=!option.job || !["printing","paused","preheating","leveling"].includes(this.source.states[entity_id]?.attributes.job_state);
        caption.textContent = "Live";
        status.textContent = "";
        action(tr("Livebild beenden","Stop live view"),"stop");
        start.onclick = () => {
          if(!option.job) return this.dismiss();
          stop();
          action(tr("Livebild starten","Start live view"),"play");
          status.textContent="";
          void poster();
        };
      };
      wait(tr("Videomodul wird geladen …","Loading video module …"),20000);
      try {
        const {connect,prepareViewer,playReceiver} = await import("/anyprinthub-static/viewer.js" + new URL(import.meta.url).search);
        if (signal.aborted) return;
        if (receiver) {
          step="receiver";
          if (!window.MediaSource?.isTypeSupported('video/mp4; codecs="avc1.42C01E"')) throw Error();
        } else await prepareViewer(option.legacy);
        if (signal.aborted || document.hidden || !canUse(this.source.states[entity_id])) return;
        step="cloud";
        wait(tr("Kamera wird geöffnet …","Opening camera …"),44000);
        // Only camera_busy guarantees that HA has sent no order. Never replay a failed start.
        const deadline = performance.now() + 5000;
        let session;
        for (;;) {
          if (signal.aborted || document.hidden || !canUse(this.source.states[entity_id])) return;
          try {
            session = await this.source.callWS({type:"anyprinthub/camera", entity_id,
              confirmed:true, legacy, revision:option.revision, ...(receiver ? {receiver:true} : {})});
            break;
          } catch (error) {
            if (signal.aborted) return;
            if (error?.code !== "camera_busy") throw error;
            if (performance.now() + 500 > deadline) {
              fail();
              status.textContent = tr("Cloud noch beschäftigt. Bitte erneut versuchen.",
                "Cloud still busy. Please try again.");
              return;
            }
            status.textContent = tr("Warte auf die Cloud …","Waiting for the cloud …");
            await new Promise(resolve => setTimeout(resolve,500));
          }
        }
        if (signal.aborted) return;
        if (session.transport === "legacy_required" && option.legacy && !legacy) {
          stop();
          poster();
          legacy = true;
          status.textContent = tr("Diese Firmware benötigt eventuell den älteren Kameramodus.",
            "This firmware may require the older camera mode.");
          action(tr("Älteren Modus starten","Start legacy mode"),"play");
          return;
        }
        video = document.createElement("video");
        video.muted = video.autoplay = video.playsInline = true;
        video.onplaying = playing;
        video.onerror = () => fail("playback");
        const playHere=async()=>{
          if(signal.aborted || !video?.srcObject || !video.paused) return;
          const stream=video.srcObject;
          try { await video.play(); }
          catch(error) {
            if(signal.aborted || stream!==video?.srcObject || error.name==="AbortError") return;
            if(error.name!=="NotAllowedError") {fail("playback");return;}
            clearTimeout(timer);
            caption.textContent=tr("Video bereit","Video ready");
            status.textContent=tr("Der Browser wartet auf deine Freigabe zur Wiedergabe.","The browser needs your permission to play.");
            action(tr("Video abspielen","Play video"),"play");
            start.onclick=()=>{wait(tr("Video startet …","Starting video …"),15000);void playHere();};
            timer=setTimeout(()=>fail("playback"),60000);
          }
        };
        video.onloadedmetadata=playHere;
        stage.replaceChildren(video,caption);
        step="join";
        wait(tr("Warte auf das erste Bild …","Waiting for video …"),30000);
        const recover = active => {
          if (signal.aborted) return;
          if (active) {
            if (stage.dataset.state === "live") wait(tr("Verbindung wird wiederhergestellt …","Reconnecting …"),12000);
          } else if (video.readyState >= 2 && !video.paused) playing();
        };
        video.onwaiting = () => {
          if (!receivedFrames || signal.aborted || bufferingTimer!==undefined) return;
          bufferingTimer = setTimeout(()=>{
            if (signal.aborted || stage.dataset.state!=="live") return;
            stage.dataset.state="buffering";
            caption.textContent=tr("Puffern …","Buffering …");
            status.textContent=tr("Video wird gepuffert …","Buffering video …");
            clearTimeout(timer);
            timer=setTimeout(()=>fail("disconnected"),12000);
          },1500);
        };
        if (receiver) {
          step="receiver";
          if (session.transport!=="receiver" || !session.ticket) throw Error();
          wait(tr("Warte auf das Kamera-Add-on …","Waiting for camera add-on …"),80000);
          try {
            await playReceiver(this.source,session.ticket,video,signal);
          } catch {
            // A closed channel must never replay the camera command.
          }
          if (!signal.aborted) fail(receivedFrames ? "disconnected" : "receiver");
          return;
        }
        await connect(session,video,signal,fail,recover,next=>{
          if(!signal.aborted) step=next;
        });
      } catch (error) {
        fail(error?.code==="WEB_SECURITY_RESTRICT" && !window.isSecureContext ? "insecure" : step);
      }
    };
  }

  async liveView(tr) {
    const body = this.openView("live", tr("Livebild", "Live view"), tr);
    const id = this.config.camera;
    add(body, "p", tr("Kamera wird geladen …", "Loading camera …")).role = "status";
    try {
      if (!cameraAvailable(this.source, id)) throw Error();
      const helpers = await window.loadCardHelpers();
      if (!body.isConnected || id !== this.config.camera || !cameraAvailable(this.source, id)) return;
      const stream = helpers.createCardElement({
        type:"picture-entity", entity:id, camera_view:"live", show_name:false, show_state:false,
        tap_action:{action:"none"}, hold_action:{action:"none"}, double_tap_action:{action:"none"}
      });
      stream.hass = this.source;
      this.stream = stream;
      body.replaceChildren(stream);
    } catch {
      body.replaceChildren();
      add(body,"p",tr("Kamera nicht verfügbar. Prüfe die Auswahl im Card-Editor.",
        "Camera unavailable. Check your selection in the card editor.")).role = "alert";
    }
  }

  historyView(tr, states, number) {
    const body = this.openView("history", tr("Druckverlauf","Print history"), tr);
    const entity = this.config.entity;
    const date = new Intl.DateTimeFormat(german(this.source) ? "de-DE" : "en-US",
      {dateStyle:"medium",timeStyle:"short",timeZone:this.source.config?.time_zone});
    const totals = add(body, "dl");
    totals.className = "counts";
    const count = (title, symbol) => {
      const field = add(totals, "div");
      add(field, "dt", title).prepend(icon(symbol));
      return add(field,"dd","—");
    };
    const reported = count(tr("Druckerzähler","Printer count"),"cube");
    const saved = count(tr("Lokal gesichert","Saved locally"),"archive");
    const sync = add(body, "p");
    sync.role = "status";
    const empty = add(body, "div");
    empty.className = "emptyHistory";
    const list = add(body, "ol");
    const note = add(body, "p");
    note.role = "status";
    const load = add(body, "button");
    const show = job => {
      const item = add(list,"li");
      const picture = job.thumbnail && /^[A-Za-z0-9+/]+=*$/.test(job.thumbnail);
      if (picture) {
        const button = add(item,"button");
        button.className = "thumbnail";
        button.setAttribute("aria-label",tr("Druckbild vergrößern","Enlarge preview"));
        button.setAttribute("aria-expanded","false");
        button.onclick = () => {
          const large = item.classList.toggle("enlarged");
          button.setAttribute("aria-expanded",String(large));
          button.setAttribute("aria-label",large ? tr("Druckbild verkleinern","Shrink preview")
            : tr("Druckbild vergrößern","Enlarge preview"));
        };
        const image = add(button,"img");
        image.alt = "";
        image.src = "data:image/png;base64," + job.thumbnail;
      } else {
        const placeholder = add(item,"div");
        placeholder.className = "placeholder";
        placeholder.append(icon("cube"));
      }
      const text = add(item,"div");
      text.className = "record";
      add(text,"b",job.name || tr("Druckauftrag", "Print job")).dir = "auto";
      if (job.date) add(text,"small",date.format(new Date(job.date)));
      const metrics = add(text,"div");
      metrics.className = "figures";
      const outcome = add(metrics,"span",states[job.result]);
      outcome.className = job.result;
      outcome.prepend(icon(job.result === "finished" ? "yes" : "close"));
      if (Number.isFinite(job.minutes)) {
        const n = Math.round(job.minutes);
        add(metrics,"span",(n >= 60 ? Math.floor(n/60)+" h " : "") + n%60 + " min").prepend(icon("clock"));
      }
      if (Number.isFinite(job.amount)) {
        const value = add(metrics,"span",(job.estimated ? "≈ " : "") + number.format(job.amount) + " " + job.unit);
        value.prepend(icon("reel"));
        if (job.estimated) value.title = tr("Slicer-Schätzung","Slicer estimate");
      }
      const grams=job.unit==="kg" && Number.isFinite(job.amount)?job.amount*1000:job.unit==="g"?job.amount:null;
      const resin=this.source.states[entity]?.attributes?.device_profile?.technology==="resin";
      const ml=job.unit==="L" && Number.isFinite(job.amount)?job.amount*1000:["ml","mL"].includes(job.unit)?job.amount:null;
      const cost=printCost(printRates(this.source,entity),resin?ml:grams,job.minutes);
      if(cost) {
        const money=v=>v.toLocaleString(this.source.language,{style:"currency",currency:"EUR"});
        const details=add(text,"details");
        details.className="sliceInfo";
        const title=add(details,"summary",tr("Kosten ≈ ","Cost ≈ ")+money(cost.total));
        title.prepend(icon("euro"));
        title.append(icon("arrow"));
        add(details,"small",tr("Material ","Material ")+money(cost.material)+" · "+tr("Strom ","Power ")+money(cost.energy)+
          " · "+number.format(cost.kwh)+" kWh");
        add(details,"small",tr("Schätzung mit den aktuellen Preisen aus Statistik.","Estimate using current rates from Statistics."));
      }
      const d=job.slicer;
      if (d) {
        const details=add(text,"details");
        details.className="sliceInfo";
        const title=add(details,"summary",tr("Druckdetails","Print details"));
        title.prepend(icon("cube"));
        title.append(icon("arrow"));
        const cells=add(details,"div");
        const fact=(key,label,unit="")=>{
          if (Number.isFinite(d[key])) add(cells,"span",label+" · "+number.format(d[key])+unit);
        };
        fact("layer_count",tr("Schichten","Layers"));
        fact("layer_height",tr("Schichthöhe","Layer height")," mm");
        fact("fill_density",tr("Füllung","Infill")," %");
        fact("nozzle_diameter",tr("Düse","Nozzle")," mm");
        fact("nozzle_temperature",tr("Düsentemperatur","Nozzle temperature")," °C");
        fact("bed_temperature",tr("Druckbett","Bed")," °C");
        if ([d.length,d.width,d.height].every(Number.isFinite))
          add(cells,"span",[d.length,d.width,d.height].map(n=>number.format(n)).join(" × ")+" mm");
        if (d.estimated_time_s) add(cells,"span",tr("Geschätzt","Estimate")+" · "+Math.round(d.estimated_time_s/60)+" min");
        fact("reason",tr("Fehlercode","Error code"));
      }
    };
    const fetchPage = async page => {
      load.hidden = true;
      note.textContent = tr("Verlauf wird geladen …","Loading history …");
      try {
        const result = await this.source.callWS({type:"anyprinthub/history", entity_id:entity, page});
        if (!body.isConnected || this.config.entity !== entity) return;
        const total = this.source.states[entity]?.attributes.print_count ?? result.total;
        reported.textContent = Number.isFinite(total) ? number.format(total) : "—";
        saved.textContent = number.format(result.saved ?? result.jobs.length);
        const waiting = ["pending","syncing"].includes(result.sync);
        sync.textContent = waiting ? tr("Cloud-Aufträge werden übernommen …","Importing cloud jobs …")
          : result.sync === "offline" ? tr("Cloud-Abgleich ausstehend. Lokale Daten bleiben verfügbar.",
            "Cloud sync pending. Local records are still available.")
          : result.sync === "storage_error" ? tr("Speichern fehlgeschlagen. Prüfe den HA-Speicher.",
            "Could not save. Check Home Assistant storage.") : "";
        if (page === 1) list.replaceChildren();
        empty.replaceChildren();
        for (const job of result.jobs) show(job);
        if (!list.childElementCount && !waiting) {
          empty.append(icon("history"));
          add(empty,"b",tr("Noch keine lokalen Aufträge","No local jobs yet"));
          if (total > 0 && result.sync === "ready")
            add(empty,"p",tr("Der Drucker meldet frühere Drucke. Die Cloud liefert dazu keine Einzelaufträge.",
              "The printer reports past prints. The cloud has no individual jobs for them."));
          add(empty,"p", tr("Neue Aufträge werden automatisch gespeichert, sobald ihr Ergebnis vorliegt.",
            "New jobs are saved automatically when their outcome is known."));
        }
        note.textContent = "";
        load.hidden = !result.more;
        load.textContent = tr("Ältere Aufträge", "Older jobs");
        load.onclick = () => fetchPage(page + 1);
        if (page === 1 && waiting && !list.childElementCount)
          this.refreshHistory = setTimeout(() => { if (body.isConnected) fetchPage(1); }, 4000);
      } catch {
        note.textContent = tr("Verlauf zurzeit nicht verfügbar.", "History currently unavailable.");
        load.hidden = false;
        load.textContent = tr("Erneut versuchen", "Retry");
        load.onclick = () => fetchPage(page);
      }
    };
    fetchPage(1);
  }

  static getConfigElement() { return document.createElement(tag + "-editor"); }
  static getStubConfig(hass) { return { entity: sources(hass)[0]?.entity_id ?? "" }; }
  getCardSize() { return Math.max(4, Math.ceil((this.shadowRoot?.querySelector("ha-card")?.offsetHeight || 0) / 50)); }
  setConfig(config) {
    if (this.config?.entity !== config.entity || this.config?.camera !== config.camera) this.dismiss();
    if (this.config?.entity !== config.entity) {
      this.shadowRoot?.querySelectorAll("details").forEach(box => box.open = false);
    }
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
    const imageId = state?.attributes?.job_image_entity;
    const preview = /^image\.[a-z0-9_]+$/.test(imageId) ? this.source.states[imageId] : null;
    const camera = this.config.camera;
    if (this.modal && (!state?.attributes?.anyprinthub ||
        (this.modal.dataset.action === "zoom" && (this.preview !== preview || this.last?.attributes.job_name !== state.attributes.job_name
          || state.state !== "online" || ["finished","cancelled","failed"].includes(state.attributes.job_state))) ||
        (this.modal.dataset.action === "live" && !cameraAvailable(this.source, camera)))) this.dismiss();
    this.modal?.onState?.(state);
    if (this.stream) this.stream.hass = this.source;
    const admin=this.source.user?.is_admin===true;
    const linked=["switch","camera","light"].map(k=>this.source.states[this.config.display?.[k]]);
    if (this.last === state && lang === this.lang && this.rendered && this.preview === preview && admin===this.admin &&
        linked.every((s,i)=>this.linked?.[i]===s)) return;
    this.linked=linked;
    this.admin=admin;
    this.preview = preview;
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
      .profile { border-bottom:1px solid var(--divider-color,#8883); padding-bottom:6px; }
      .profile[open] { padding-bottom:14px; }
      .profile dl { grid-template-columns:repeat(auto-fit,minmax(min(120px,100%),1fr)); gap:12px; }
      .profile dt { overflow-wrap:anywhere; }
      .profile h4 { margin:14px 0 6px; font-size:.86rem; font-weight:600; }
      .profile ul { display:flex; flex-wrap:wrap; gap:6px; list-style:none; margin:0; padding:0; }
      .profile li { border-radius:8px; padding:4px 8px; font-size:.81rem; overflow-wrap:anywhere;
        background:color-mix(in srgb,var(--primary-color,#1688ab) 10%,transparent); }
      .profile .note { margin-top:8px; font-size:.83rem; color:var(--secondary-text-color); }
      svg { width:18px; height:18px; flex:none; stroke:currentColor; stroke-width:1.75;
        stroke-linecap:round; stroke-linejoin:round; fill:none; vertical-align:middle; }
      button { color:inherit; font:inherit; background:none; border:none; cursor:pointer; padding:0;
        min-width:44px; min-height:44px; border-radius:12px; }
      button:focus-visible { outline:2px solid var(--primary-color,#1688ab); outline-offset:2px; }
      button:hover { background-color:color-mix(in srgb,var(--primary-color,#1688ab) 12%,transparent); }
      .identity .model { flex:none; width:clamp(72px,22%,104px); border-radius:16px;
        background:color-mix(in srgb,var(--primary-color,#1688ab) 9%,transparent); }
      .identity .model svg { display:block; width:100%; height:auto; background:none; box-sizing:border-box; padding:3px; }
      svg.machine { stroke:none; }
      .identity .name { flex:1; min-width:0; }
      .name small { display:block; font-size:.86rem; margin-top:4px; color:var(--secondary-text-color); }
      .actions { display:flex; gap:8px; margin-top:14px; }
      .actions button { display:flex; flex:1; justify-content:center; align-items:center; gap:7px;
        padding:6px; border:1px solid var(--divider-color,#8885); font-size:.9rem; font-weight:500;
        overflow-wrap:anywhere; }
      .actions { flex-wrap:wrap; }
      .actions button { min-width:max-content; }
      .library { overflow-wrap:anywhere; line-height:1.4; }
      .library small { color:var(--secondary-text-color,#657486); display:block; font-size:.82rem; margin-top:3px; }
      dialog .library button { display:flex; align-items:center; justify-content:center; gap:7px; padding:10px; min-height:44px;
        border:1px solid transparent; font-size:.91rem; line-height:1.35; }
      .library h4,.library label { display:flex; align-items:center; gap:9px; margin:14px 0 6px; }
      .library label { justify-content:space-between; margin:0; padding:10px 0; border-top:1px solid #8883; }
      .library input[type=checkbox] { width:21px; height:21px; flex:none; accent-color:#12756d; }
      .library .fileTabs,.library .fileTools { display:grid; grid-template-columns:repeat(3,1fr); gap:5px; }
      .library .fileTools { grid-template-columns:minmax(0,1fr) auto 40px; margin-top:14px; }
      .fileTools select,.fileTools input { background:var(--secondary-background-color,#8881); color:inherit; font:inherit;
        border:1px solid var(--divider-color,#8885); border-radius:10px; min-width:0; padding:7px; }
      .fileTools option { color:var(--primary-text-color,#222); background:var(--card-background-color,#fff); }
      dialog .fileTools button { margin:0; font-size:1.2rem; }
      dialog .library button[aria-pressed=true] { border-color:var(--primary-color,#1688ab);
        background:color-mix(in srgb,var(--primary-color,#1688ab) 13%,transparent); font-weight:600; }
      dialog .library button:enabled:hover { border-color:var(--primary-color,#1688ab); }
      dialog .library button.primary { background:#126560; color:white; margin-top:16px; }
      dialog .library button:disabled { opacity:.48; }
      dialog .library button.fileRow { text-align:left; justify-content:flex-start; gap:12px; }
      .fileRow .arrow { transform:rotate(-90deg); margin-left:auto; }
      .library .fileIcon,.library .fileHero { flex:none; display:grid; place-items:center; border-radius:10px;
        background:var(--ha-card-background,var(--card-background-color,#fff)); color:var(--primary-color,#1688ab); width:48px; height:48px; }
      .library .fileHero { width:32%; height:auto; }
      .library .fileHero svg { width:60%; height:60%; }
      .fileHeader { display:flex; align-items:center; gap:12px; }
      .fileIcon img { max-height:48px; }
      .fileHero img { max-height:160px; }
      .library .chipColor { flex:none; width:19px; height:19px; border-radius:50%; box-shadow:inset 0 0 0 1px #8887; }
      .library .preflight { margin:12px 0; padding:13px; border-radius:14px; background:var(--secondary-background-color); }
      .preflight strong,.preflight>div,.autoMap,.autoMap span,.variantNote b,.materialForm .modeHint { display:flex; align-items:center; gap:7px; }
      .preflight svg,.variantNote svg,.autoMap svg,.materialForm .modeHint svg { width:18px; height:18px; flex:none; }
      .preflight>div { margin-top:10px; font-size:.84rem; }
      .preflight>div span { min-width:64px; }
      .preflight>div b { margin-left:auto; text-align:right; overflow-wrap:anywhere; }
      @media(max-width:440px) {
        .preflight>div { display:grid; grid-template-columns:18px minmax(0,1fr) 18px; gap:3px 7px; }
        .preflight>div b { grid-row:2; grid-column:2/4; text-align:left; margin-left:0; }
        .preflight>div svg:last-child { grid-row:1; grid-column:3; }
      }
      .preflight .match svg:last-child { color:var(--primary-color); }
      .preflight .unknown svg:last-child,.variantNote svg { color:var(--warning-color,#d99736); }
      .preflight .mismatch { color:var(--error-color,#ce4949); }
      .library .autoMap { flex-wrap:wrap; justify-content:space-between; margin:10px 0; font-size:.86rem; }
      dialog .library .autoMap button { width:auto; min-width:102px; margin:0; }
      .library .variantNote,.materialForm .modeHint { padding:12px; margin:12px 0; border-radius:12px;
        background:var(--secondary-background-color); border-left:3px solid var(--warning-color,#d99736); }
      .library .variantNote label { min-height:44px; cursor:pointer; }
      .library .variantNote p { line-height:1.45; }
      .materialForm .profileReel { display:grid; grid-template-columns:78px minmax(0,1fr); align-items:center; gap:12px; margin:4px 0 12px; }
      .profileReel strong,.profileReel small,.rollFacts small,.rollFacts b { display:block; overflow-wrap:anywhere; }
      .profileReel small { margin-top:5px; }
      .materialForm .rollFacts { display:grid; grid-template-columns:repeat(auto-fit,minmax(74px,1fr)); gap:6px; }
      .rollFacts div { border-radius:10px; padding:9px; background:var(--secondary-background-color); }
      .rollFacts b { margin-top:4px; font-size:.9rem; }
      .rollFacts.booked {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-top:12px;}
      .materialForm progress { accent-color:var(--primary-color); width:100%; }
      .materialForm .tintList label { display:grid; align-items:center; grid-template-columns:52px minmax(78px,1fr) auto; gap:7px; }
      .materialForm .tintList input { width:100%; min-width:0; height:44px; margin:0; font-family:monospace; }
      .materialForm .tintList input[type=color] { padding:2px; cursor:pointer; }
      .materialForm .tintList input[aria-invalid=true] { border-color:var(--error-color,#ce4949); }
      dialog .materialForm .tintList button { width:auto; font-size:.78rem; margin:0; padding:5px; }
      .materialForm .threadPreview { height:42px; border-radius:10px; margin:8px 0; }
      .materialForm { overflow-wrap:anywhere; }
      .materialForm select { max-width:100%; }
      .library .spoolChoice { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(158px,100%),1fr)); gap:5px; }
      dialog .library .spoolChoice button { justify-content:flex-start; text-align:left; margin:0; }
      @media(max-width:440px) {
        dialog .fileTabs button { flex-direction:column; padding:7px 3px; font-size:.82rem; }
        .library .fileTools select { max-width:90px; }
      }
      dialog .library .fileDrop { border:1.5px dashed var(--primary-color,#1688ab); gap:13px;
        padding:15px 9px; text-align:left; background:color-mix(in srgb,var(--primary-color,#1688ab) 7%,transparent); }
      dialog .fileDrop svg { width:27px; height:27px; color:var(--primary-color,#1688ab); }
      dialog .library .fileDrop.drag { background:color-mix(in srgb,var(--primary-color,#1688ab) 20%,transparent); }
      dialog .library button.danger { color:white; background:#ab3038; }
      dialog .library button.removeFile { color:var(--error-color,#c63640); background:none; }
      .quote { padding:0 14px 12px; border-radius:14px; background:var(--secondary-background-color,#8881); }
      .quoteTop,.printMeta,.printOptions { display:flex; gap:9px; align-items:center; flex-wrap:wrap; }
      .quoteTop { justify-content:space-between; padding:13px 0; }
      .quoteTop strong { margin:0; color:var(--primary-color,#1688ab); font-size:1.04rem; }
      .quoteLine { display:grid; grid-template-columns:38px minmax(0,1fr) auto; align-items:center;
        padding:13px 0 3px; border-top:1px solid var(--divider-color,#8885); gap:3px 9px; font-size:.94rem; }
      .quoteLine .balance { grid-column:2/-1; margin:0; }
      .replacement { padding:10px; margin:4px 0 12px; border-radius:12px; display:grid; gap:6px;
        overflow-wrap:anywhere; background:color-mix(in srgb,var(--primary-color,#1688ab) 10%,transparent); }
      .replacement b,.replacement div,.aceFeedback { display:flex; gap:6px; align-items:center; }
      .replacement svg,.aceFeedback svg,.slot svg { width:17px; height:17px; flex:none; }
      .aceFeedback { padding:7px; font-size:.84rem; border-radius:8px; background:#8881; margin:8px 0; }
      .slot .bay { display:flex; align-items:center; justify-content:center; gap:2px; margin-top:4px; font-size:.73rem; }
      .slot .bay svg { width:13px; height:13px; }
      .quoteAmount { text-align:right; font-variant-numeric:tabular-nums; align-self:start; }
      .quoteReel { width:37px; height:37px; border-radius:50%; display:grid; place-items:center;
        background:var(--card-background-color,#fff); color:var(--secondary-text-color); }
      .quoteReel svg { width:28px; height:28px; stroke-width:2.5; filter:drop-shadow(0 0 1px #5559); }
      .printMeta { flex-wrap:nowrap; margin:16px 0; gap:12px; }
      .printMeta > svg { width:32px; height:32px; color:var(--primary-color,#1688ab); }
      .printOptions { margin-block:13px; font-size:.84rem; }
      .printOptions span { display:inline-flex; gap:5px; align-items:center; border-radius:8px;
        padding:5px 9px; background:color-mix(in srgb,var(--primary-color,#1688ab) 10%,transparent); }
      .printOptions svg { width:16px; height:16px; color:var(--primary-color,#1688ab); }
      dialog .library .safety { flex-direction:row-reverse; justify-content:flex-end; padding:14px 0 7px; font-size:.95rem; }
      .library .confirmTime { text-align:center; margin:8px auto 0; }
      .library input[type=file][hidden] { display:none; }
      .library .spoolChoice small.rollLow,.library .quote small.rollLow { color:var(--warning-color,#bf6415); }
      dialog .library .spoolChoice button { display:grid; grid-template-columns:20px minmax(0,1fr) 15px;
        padding:9px 7px; grid-gap:6px; justify-content:stretch; align-items:center; }
      dialog .library .spoolChoice button svg { width:16px; height:16px; }
      dialog .library .spoolChoice button small { font-weight:400; }
      dialog .library .spoolChoice button b { font-size:.84rem; }
      dialog .library .rollRow { display:grid; grid-template-columns:46px minmax(0,1fr) auto; gap:11px; text-align:left; }
      dialog .library .rollRow[hidden] { display:none; }
      .rollSearch { width:100%; padding:11px; margin-top:12px; font-size:16px; border:1px solid #8886;
        border-radius:10px; background:var(--secondary-background-color,#8881); color:inherit; }
      .rollRow > span:last-child { text-align:right; }
      .rollWheel { width:46px; height:46px; flex:none; border-radius:50%; display:grid; place-items:center;
        background:conic-gradient(var(--thread) var(--level),#8995a53b 0);
        box-shadow:inset 0 0 0 2px #8995a586; }
      .rollWheel b { display:grid; place-items:center; width:23px; height:23px; border-radius:50%;
        color:var(--primary-text-color,#202c39); background:var(--card-background-color,#fff); font-size:.8rem; }
      .stockFilter {display:flex;gap:6px;flex-wrap:wrap;}
      dialog .library .stockFilter button {width:auto;flex:1;padding:6px 3px;font-size:.81rem;}
      .usageChart,.shopping {padding:13px;border:1px solid var(--divider-color);border-radius:14px;margin:14px 0;overflow-wrap:anywhere;}
      .usageChart h4 {margin:0 0 8px;}
      .usageChart select {width:100%;min-height:44px;font-size:1rem;border-radius:10px;padding:8px;
        border:1px solid var(--divider-color);background:var(--secondary-background-color,var(--card-background-color));color:inherit;}
      .usageBar {display:grid;gap:7px;grid-template-columns:1fr auto;margin:15px 0;}
      .usageBar div {grid-column:1/-1;background:var(--divider-color);border-radius:8px;}
      .usageBar i {display:block;height:8px;background:var(--primary-color);border-radius:8px;box-shadow:inset 0 0 0 1px #8887;}
      .shopping summary {cursor:pointer;min-height:32px;line-height:32px;}
      .shopping div {border-top:1px solid var(--divider-color);padding:10px 0;}
      .shopping small {display:block;line-height:1.6;}
      .stockLine span {flex:1;text-align:start;}
      .inventory progress { margin:18px 0 9px; }
      .rollMass { color:var(--primary-color,#1688ab); }
      .slot small.rollLow,.rollLow,dialog .inventory small.rollLow { color:var(--warning-color,#bf6415); }
      .rollStat { margin:8px 0; background:var(--secondary-background-color,#8881); border-radius:12px;
        padding:14px; display:grid; grid-template-columns:1fr auto; gap:4px 8px; align-items:center; }
      .rollStat small { grid-column:2; justify-self:end; }
      .inventory .fileHeader > div,.rollRow > span {min-width:0;overflow-wrap:anywhere;}
      .rollPreview,.rollNotice {padding:12px;background:var(--secondary-background-color,#8881);border-radius:12px;}
      .rollNotice {border-inline-start:3px solid var(--warning-color,#bf6415);}
      .rollForm {container-type:inline-size;}
      .rollForm .rollFields {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 12px;align-items:end;}
      @container (max-width:290px) {.rollForm .rollFields {grid-template-columns:minmax(0,1fr);}}
      .rollForm input::placeholder,.rollSearch::placeholder {color:var(--secondary-text-color,#657486);opacity:1;}
      .rollForm input {font:inherit;font-size:16px;width:100%;border:1px solid #8886;box-sizing:border-box;
        height:44px;border-radius:9px;min-width:0;padding:9px;background:var(--secondary-background-color,#8881);color:inherit;}
      .rollForm input[type=color] {cursor:pointer;padding:4px 7px;}
      .inventory form.rollForm label {display:grid;grid-template-columns:minmax(0,1fr);gap:4px;border:0;padding:5px 0;font-size:.86rem;}
      .inventory form.rollForm h4 {margin-top:16px;}
      .rollForm details {margin-top:10px;}
      .inventory .rollForm summary {display:flex;align-items:center;gap:7px;cursor:pointer;padding:12px 8px;font-size:.86rem;
        background:var(--secondary-background-color,#8881);border-radius:10px;}
      .rollForm summary svg {width:18px;height:18px;flex:none;}
      .inventory .rollForm summary::after {content:"+";margin-inline-start:auto;font-size:1.2rem;}
      .inventory .rollForm details[open] summary::after {content:"−";}
      dialog .library .reviewSlots {border-color:var(--warning-color,#bf6415);}
      dialog .library .weighApply {margin-bottom:5px;}
      .inventory h3 { font-size:1.04rem; }
      .inventory .fileTabs button { min-width:0; }
      @media(max-width:520px) { dialog .inventory .fileTabs button { flex-direction:column; padding:6px 1px; font-size:.8rem; } }
      .actions svg { color:var(--primary-color,#1688ab); }
      .actions .live { background:color-mix(in srgb,var(--primary-color,#1688ab) 10%,transparent); border:0; }
      .zoom { float:right; margin:0 0 6px 10px; width:28%; max-width:110px; position:relative; }
      .zoom img { display:block; width:100%; aspect-ratio:1; object-fit:contain; border-radius:10px; }
      .zoom svg { position:absolute; right:0; bottom:0; padding:3px; background:#0d1828ad; color:white; border-radius:6px; }
      .run { display:flow-root; }
      .run dl,.run progress { clear:both; }
      dialog { color:var(--primary-text-color,#202c39); background:var(--ha-card-background,var(--card-background-color,#fff));
        width:min(540px,94vw); max-width:100vw; max-height:90dvh; border:0; padding:0; border-radius:20px;
        box-shadow:0 16px 75px #0004; overscroll-behavior:contain; }
      dialog::backdrop { background:#04101f9c; }
      dialog[open] { display:flex; flex-direction:column; }
      dialog header { padding:8px 10px 8px 18px; border-bottom:1px solid var(--divider-color,#8884); gap:4px; flex-wrap:nowrap; }
      dialog header svg { width:22px; height:22px; }
      dialog .view { overflow:auto; padding:0 18px 16px; }
      dialog .view p { color:var(--secondary-text-color); font-size:.9rem; }
      dialog .view p:empty { display:none; }
      dialog .view button { width:100%; margin-top:8px; background:var(--secondary-background-color,#8882); }
      .hardware { border-top:1px solid var(--divider-color,#8883); }
      .hardware h4 { font-size:.94rem; font-weight:600; margin:12px 0 8px; }
      .hardwareGrid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(204px,100%),1fr)); gap:7px; }
      .hardwareGrid button,.hwValue,.hardwareForm .hwChoices button { display:flex; text-align:left;
        padding:10px; align-items:center; gap:9px; font-size:.92rem; line-height:1.35; overflow-wrap:anywhere; }
      .hardwareGrid button,.hwValue { background:var(--secondary-background-color,#8881); border-radius:12px; }
      .hardwareGrid button:enabled:hover,.hardwareForm .hwChoices button:focus-visible {
        box-shadow:inset 0 0 0 2px var(--primary-color,#1688ab); }
      .hardwareGrid button:disabled,.hardwareForm .hwChoices button:disabled { cursor:default; opacity:1; }
      .hardwareGrid span,.hwValue span { flex:1; }
      .hardwareGrid small,.hwValue small { display:block; font-size:.81rem; color:var(--secondary-text-color); }
      .hardwareGrid b,.hwValue b { display:block; font-weight:550; }
      span.part { display:block; width:52px; height:52px; flex:none; border-radius:12px;
        background:url("/anyprinthub-static/hardware.webp") no-repeat 0 0 / 300% 200%; }
      span.part.steel { background-position:50% 0; }
      span.part.lamp { background-position:100% 0; }
      span.part.unlit { filter:grayscale(1); opacity:.72; }
      span.part.textured_pei_plate { background-position:0 100%; }
      span.part.smooth_transfer_plate { background-position:50% 100%; }
      span.part.low_temperature_plate { background-position:100% 100%; }
      .hardwareForm span.part { width:62px; height:62px; }
      .hardwareForm .plates span.part { width:84px; height:84px; }
      .hwChoices small,.hwChoices b { display:block; }
      .hwChoices b { font-size:1.04rem; }
      .hardwareGrid svg:not(.part):first-child,.hwValue svg:not(.part),.hwChoices svg:not(.part):first-child {
        width:25px; height:25px; margin:0 8px; stroke:currentColor; color:var(--primary-color,#1887aa); }
      .hardwareGrid .lock,.hardwareGrid .chevron { color:var(--secondary-text-color); }
      .hwChoices,.hardwareForm .aceReview { display:grid; gap:8px; grid-template-columns:repeat(2,minmax(0,1fr)); }
      .hardwareForm .aceReview { padding:8px; }
      .hardwareForm .aceReview .hwValue { background:none; flex-direction:column; text-align:center; }
      .hardwareForm .hwChoices button { position:relative; flex-direction:column; text-align:center; margin:0; }
      .hardwareForm .hwChoices button[aria-current] { background:color-mix(in srgb,var(--primary-color,#1688ab) 12%,transparent);
        box-shadow:inset 0 0 0 2px var(--primary-color,#1688ab); }
      .hwChoices .yes { position:absolute; top:6px; right:6px; color:var(--primary-color,#1688ab); }
      .hwChoices.plates { grid-template-columns:1fr; }
      .hardwareForm .hwChoices.plates button { flex-direction:row; text-align:left; padding-right:28px; }
      .hwStepper { display:grid; grid-template-columns:48px minmax(0,1fr) 48px; gap:10px; margin-top:10px; }
      .hardwareForm .hwStepper input,.hardwareForm .hwStepper button { margin:0; text-align:center; font-size:1.25rem; }
      .hardwareForm input[type=range] { margin-inline:0; accent-color:var(--primary-color,#1688ab); }
      .aceGrid,.aceTools,.palette { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin-top:10px; }
      .aceTools button,.aceForm button { display:flex; align-items:center; justify-content:center;
        padding:8px; gap:6px; background:var(--secondary-background-color,#8881); font-size:.9rem; font-weight:500; }
      .aceTools button:only-child { grid-column:1/-1; }
      .aceTools button[aria-checked=true],.aceForm .presets button[aria-pressed=true] {
        color:var(--primary-text-color); background:color-mix(in srgb,var(--primary-color,#1688ab) 15%,transparent);
        box-shadow:inset 0 0 0 2px var(--primary-color,#1688ab); }
      .aceTools button:disabled,.aceForm button:disabled { opacity:.58; cursor:default; }
      .aceForm button[hidden] { display:none; }
      .aceForm,.aceTools { overflow-wrap:anywhere; }
      .aceForm .aceReview,.aceReel { border-radius:14px; padding:16px; line-height:1.55;
        background:color-mix(in srgb,var(--primary-color,#1688ab) 9%,transparent); }
      .aceReel,.customColor { display:flex; align-items:center; gap:16px; }
      .aceReel .spool { margin:0; width:72px; }
      .aceForm label { display:block; font-size:.9rem; margin:12px 0 6px; }
      .aceForm label.customColor { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
      .aceForm select,.aceForm input { display:block; width:100%; min-width:0; border-radius:10px; font:inherit;
        font-size:1rem; border:1px solid var(--divider-color,#8886); min-height:46px; margin-top:6px; padding:6px;
        color:inherit; background:var(--card-background-color,#fff); box-sizing:border-box; }
      .aceForm input:invalid { border-color:var(--error-color,#c8423c); }
      .aceForm input[type=color] { width:52px; margin:0 0 0 auto; padding:2px; }
      .aceForm small,.aceForm .presets span,.aceNote { font-size:.81rem; color:var(--secondary-text-color); }
      .aceNote { margin-top:10px; }
      .aceForm .presets strong { margin:0; font-size:.94rem; }
      .aceForm .presets button { flex-direction:column; gap:2px; line-height:1.4; margin:0; padding:10px 3px; }
      .aceForm .palette { grid-template-columns:repeat(6,minmax(0,1fr)); gap:5px; }
      @media(max-width:350px) { .aceForm .palette { grid-template-columns:repeat(4,minmax(0,1fr)); } }
      .aceForm .palette button { margin:0; background:var(--swatch); border:1px solid #8886; border-radius:50%;
        width:44px; height:44px; justify-self:center; }
      .palette button[aria-pressed=true]::after { content:""; width:12px; height:12px; border-radius:50%;
        border:3px solid white; box-shadow:0 0 0 2px #17273c; }
      dialog .aceForm button.primary { background:#126560; color:#fff; }
      .materials button.slot { width:100%; min-width:0; background-color:var(--secondary-background-color,#8881); }
      .materials button.slot:hover,.aceTools button:enabled:hover,.aceForm button:hover { box-shadow:inset 0 0 0 2px var(--primary-color,#1688ab); }
      .materials button.slot.fed { border-color:var(--primary-color,#1688ab); }
      .counts { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
      .counts > div { background:color-mix(in srgb,var(--primary-color,#1688ab) 9%,transparent);
        padding:12px; border-radius:14px; }
      .counts dt { display:flex; gap:5px; align-items:center; overflow-wrap:anywhere; }
      .counts svg { width:17px; color:var(--primary-color,#1688ab); }
      .counts dd { font-size:1.55rem; font-weight:600; }
      .emptyHistory:not(:empty) { text-align:center; padding:24px 4px 8px; line-height:1.45; }
      .emptyHistory b { display:block; margin-top:10px; }
      .emptyHistory svg { width:32px; height:32px; color:var(--primary-color,#1688ab); }
      dialog ol { margin:0; padding:0; }
      dialog li { display:flex; gap:12px; padding:14px 0; align-items:center; line-height:1.45; overflow-wrap:anywhere; }
      dialog li + li { border-top:1px solid var(--divider-color,#8883); }
      dialog .view .thumbnail, .placeholder { flex:none; width:58px; height:58px; border-radius:12px;
        margin:0; padding:4px; display:grid; place-items:center; box-sizing:border-box;
        background:color-mix(in srgb,var(--secondary-text-color,#888) 11%,transparent); }
      .thumbnail img { width:100%; height:100%; max-height:50px; object-fit:contain; }
      .enlarged { flex-direction:column; }
      dialog .view .enlarged .thumbnail { width:100%; height:160px; }
      .enlarged .thumbnail img { max-height:144px; }
      .placeholder svg { color:var(--secondary-text-color); width:25px; height:25px; }
      .guide { margin:12px 0; border:1px solid var(--divider-color); border-radius:14px; padding:0 12px; }
      .guide summary { min-height:46px; gap:7px; flex-wrap:wrap; cursor:pointer; }
      .guide summary small { margin-left:auto; font-size:.76rem; font-weight:500; color:var(--secondary-text-color); }
      .prefTools { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(185px,100%),1fr)); gap:7px; margin:9px 0; }
      .prefTools:empty { display:none; }
      .prefTools button,.prefBody button,.prefBody select { min-height:44px; padding:8px 11px; border-radius:11px;
        border:1px solid var(--divider-color); background:var(--secondary-background-color); color:inherit; font:inherit; cursor:pointer; }
      .prefTools button { display:flex; align-items:center; gap:7px; text-align:left; font-size:.85rem; }
      .prefTools button svg:last-child { margin-left:auto; transform:rotate(-90deg); }
      .prefBody { display:grid; gap:12px; overflow-wrap:anywhere; }
      .prefBody li { padding:9px 0; }
      .prefBody small,.guide > small { display:block; line-height:1.45; color:var(--secondary-text-color); }
      .prefRow { display:flex; align-items:center; flex-wrap:wrap; gap:8px; padding:9px 0; border-bottom:1px solid var(--divider-color); }
      .prefRow span { flex:1 1 124px; }
      .prefRow button { min-width:76px; }
      .prefRow button[aria-pressed=true] { border-color:currentColor; color:var(--primary-color); }
      .prefRow input { flex:1 1 65%; min-width:0; accent-color:var(--primary-color); min-height:44px; }
      .prefRow output { font-weight:700; min-width:3ch; }
      .prefBody button.destructive { background:#a12e31; color:white; }
      .prefBody button:disabled { opacity:.5; cursor:default; }
      .guide h4 { margin:12px 0 6px; font-size:.85rem; }
      .guideFlags { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(184px,100%),1fr)); gap:6px; }
      .guideFlags div,.fwRow,.diagDownload,.partOpen,.partPicker label { display:flex; align-items:center; gap:8px; min-height:44px; }
      .guideFlags div { font-size:.83rem; background:var(--secondary-background-color); padding:0 9px; border-radius:9px; }
      .guideFlags b,.fwRow span { margin-left:auto; }
      .guideFlags .enabled svg,.guideFlags .enabled b { color:var(--primary-color); }
      .fwRow { padding:8px 0; border-top:1px solid var(--divider-color); font-size:.85rem; flex-wrap:wrap; }
      .fwRow small { display:block; font-size:.8rem; color:var(--secondary-text-color); }
      .reviewFirmware,.updateReview button {display:block;width:100%;min-height:44px;background:var(--secondary-background-color,#8881);border-radius:11px;color:inherit;padding:8px;cursor:pointer;}
      .reviewFirmware {border:1px solid var(--divider-color);}
      .reviewFirmware:disabled {opacity:.55;cursor:default;}
      .prefBody.updateReview {gap:10px;padding-top:14px;}
      .updateReview h3,.updateReview p {margin:4px 0;line-height:1.55;}
      .updateReview label {display:flex;align-items:center;gap:12px;padding:12px 0;line-height:1.55;}
      .updateReview input {width:22px;height:22px;flex:none;}
      .updateReview button {margin:8px 0;}
      .fwRow progress { width:100%; accent-color:var(--primary-color); }
      .diagDownload,.partOpen { padding:9px 14px; border:0; border-radius:10px; cursor:pointer; margin:12px 0 5px;
        background:var(--secondary-background-color); font:inherit; font-weight:600; color:var(--primary-text-color); }
      .guide svg,.partPicker svg,.partOpen svg,.diagDownload svg { width:19px; height:19px; flex:none; }
      .partPicker label { padding:6px 12px; margin:6px 0; border:1px solid var(--divider-color); border-radius:10px; cursor:pointer; }
      .partPicker label:has(:checked) { border-color:var(--primary-color); }
      .partPicker input { width:20px; height:20px; accent-color:var(--primary-color); flex:none; }
      .partPicker span,.partPicker p { overflow-wrap:anywhere; }
      .partPicker button.destructive { background:#a12e31; color:white; }
      .partPicker button:disabled { opacity:.5; }
      .dryGuide { border-radius:12px; background:var(--secondary-background-color); padding:12px; margin:8px 0 14px; }
      .dryGuide strong { display:block; margin-bottom:5px; }
      .dryGuide .limit { font-weight:600; color:var(--warning-color,#bf7500); }
      .wbStrip { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(138px,100%),1fr)); gap:6px; margin:10px 0; }
      .exposure {margin:14px 0;}
      .exposure>strong {display:flex;align-items:center;gap:8px;margin-bottom:8px;}
      .exposure svg {color:var(--primary-color);}
      .exposure>div {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;}
      .exposure>div>div {background:var(--secondary-background-color);padding:10px;border-radius:10px;}
      .exposure small,.exposure b {display:block;overflow-wrap:anywhere;}
      .exposure small {color:var(--secondary-text-color);font-size:.77rem;}
      .wbStrip>div { display:flex; align-items:center; gap:9px; padding:9px; border-radius:11px;
        background:var(--secondary-background-color,#8881); min-width:0; overflow-wrap:anywhere; }
      .wbStrip svg,.wbIssue svg { width:18px; height:18px; flex:none; color:var(--primary-color); }
      .wbStrip b,.wbStrip small { display:block; font-size:.84rem; }
      .wbStrip small { font-size:.75rem; color:var(--secondary-text-color); }
      .wbIssue { border-left:3px solid var(--error-color,#b63b40); padding:10px; margin:10px 0;
        background:var(--secondary-background-color,#8881); overflow-wrap:anywhere; }
      .wbIssue b { display:flex; align-items:center; gap:6px; margin-bottom:5px; }
      .wbIssue a { display:inline-block; padding:8px 0; color:var(--primary-color); }
      .sliceInfo>div { display:grid; gap:4px; padding-top:6px; color:var(--secondary-text-color); overflow-wrap:anywhere; }
      .record { min-width:0; flex:1; }
      .record b, .record small { display:block; }
      .record small { color:var(--secondary-text-color); margin:2px 0 6px; }
      .figures { display:flex; flex-wrap:wrap; align-items:center; gap:5px 12px; }
      .figures span { display:inline-flex; align-items:center; gap:4px; font-size:.84rem; font-variant-numeric:tabular-nums; }
      .figures svg { width:15px; height:15px; color:var(--secondary-text-color); }
      .figures span[class] { border-radius:7px; padding:2px 6px; background:var(--secondary-background-color,#8882); }
      .figures .finished svg { color:var(--success-color,#279565); }
      .figures .cancelled svg { color:var(--warning-color,#b87118); }
      .figures .failed svg { color:var(--error-color,#c63e3e); }
      @media(max-width:370px) {
        dialog .view { padding-inline:12px; }
        .counts > div { padding:9px; }
        .counts dt { flex-wrap:wrap; gap:3px; }
        dialog li { gap:9px; }
      }
      dialog.full { width:100vw; height:100dvh; max-height:100dvh; border-radius:0; margin:0; }
      dialog[data-action=native] .view { display:flex; flex-direction:column; padding:0; flex:1; }
      .screen { position:relative; display:grid; place-items:center; background:radial-gradient(ellipse at 50% 70%,#27384a,#0c1521);
        aspect-ratio:16/9; width:100%; min-height:100px; color:#e7f2ff; overflow:hidden; }
      .screen > svg,.screen > img { position:absolute; width:76%; height:76%; object-fit:contain; }
      .platePreview {position:relative;aspect-ratio:4/3;max-height:380px;margin-top:12px;border-radius:14px;overflow:hidden;background:#142235;}
      .library label select {min-width:0;max-width:62%;}
      .fileHero.objectPreview { position:relative; background:#142235; min-height:96px; }
      .fileHero.objectPreview small { position:absolute; bottom:0; color:white; background:#0b1528ad; pointer-events:none; }
      .pathView { width:100%; height:100%; position:absolute; inset:0; cursor:grab; touch-action:none; }
      .pathView:active { cursor:grabbing; }
      .screen:has(.pathView) { min-height:264px; }
      .screen .pathView { inset:39px 0 42px; height:calc(100% - 81px); }
      .screen .complete { color:#80f6c2; }
      .pathTools,.pathInfo { position:absolute; z-index:1; background:#0b1528de; color:#f2fbff; }
      .pathTools { display:flex; top:9px; right:9px; border-radius:12px; }
      .screen .pathTools button { display:grid; place-items:center; padding:0; color:inherit; font-size:1.2rem;
        margin:0; min-width:0; width:38px; min-height:38px; border-radius:10px; background:transparent; }
      .pathTools button[hidden] { display:none; }
      .screen .pathTools button:hover,.screen .pathTools button[aria-pressed=true] { background:#4ba99e50; color:#a4f6ed; }
      .pathInfo { bottom:10px; left:12px; right:12px; padding:8px 11px; border-radius:10px;
        font-size:.8rem; font-variant-numeric:tabular-nums; pointer-events:none; }
      .pathInfo progress:not([hidden]) { display:block; width:100%; height:5px; margin:5px 0 0; accent-color:#65e8c9; }
      .screen:has(.pathView) { container-type:inline-size; }
      @container(max-width:335px) {
        .screen .pathTools { top:5px; right:5px; }
        .screen .pathTools button { width:34px; }
        .screen:has(.pathView)>span { left:5px; padding:5px 6px; font-size:.68rem; }
      }
      .screen > span { z-index:1; pointer-events:none; }
      dialog .view button.chooseModel { display:flex; align-items:center; justify-content:center; gap:8px;
        min-height:40px; font-size:.9rem; }
      dialog .view .chooseModel svg { width:19px; }
      .screen > video { position:absolute; width:100%; height:100%; object-fit:contain; background:#070b12; }
      .screen > span { position:absolute; left:12px; top:12px; font-size:.75rem; font-weight:600; color:white;
        background:#0b1528de; padding:5px 10px; border-radius:14px; display:flex; gap:6px; align-items:center; }
      .screen:is([data-state=live],[data-state=loading],[data-state=buffering]) > span::before {
        content:""; width:8px; height:8px; border-radius:50%; background:#4be5ac; }
      .screen:is([data-state=loading],[data-state=buffering]) > span::before { background:none; border:2px solid #ffffff44; border-top-color:white;
        animation:aph-spin 1s linear infinite; }
      @keyframes aph-spin { to { transform:rotate(360deg); } }
      @media (prefers-reduced-motion:reduce) { .screen[data-state=loading] > span::before { animation:none; } }
      dialog.full .screen { flex:1 1 auto; aspect-ratio:auto; }
      dialog[data-action=native] section { padding:14px 18px max(16px,env(safe-area-inset-bottom)); }
      dialog[data-action=native] section div { display:flex; align-items:center; gap:8px; }
      dialog[data-action=native] section div[hidden] { display:none; }
      dialog[data-action=native] section.cameraControls { margin-top:0; font-size:.88rem; }
      .receiverHint { grid-column:1/-1; min-width:0; margin-top:12px; padding:12px 14px;
        border-radius:12px; background:color-mix(in srgb,var(--primary-color,#1688ab) 8%,transparent); }
      .receiverHint .setupHeading { flex-wrap:wrap; min-height:24px; }
      .receiverHint .setupHeading b:first-child { margin-inline-end:auto; }
      .receiverHint .setupHeading :is(time,b:last-of-type) { white-space:nowrap; }
      .receiverHint time { font-variant-numeric:tabular-nums; color:var(--secondary-text-color); }
      .receiverHint progress { width:100%; height:7px; margin:9px 0; accent-color:var(--primary-color,#1688ab); }
      .receiverHint ol { margin:0; padding:0; }
      .receiverHint li { display:grid; grid-template-columns:18px 1fr; gap:9px; text-align:center;
        border:0; padding:5px 0; color:var(--secondary-text-color); }
      .receiverHint li span { text-align:start; }
      .receiverHint li svg { width:18px; color:var(--success-color,#279565); }
      .receiverHint li.current { font-weight:600; color:var(--primary-text-color); }
      @media (prefers-reduced-motion:reduce) {
        .receiverHint progress { display:none; }
        .screen[data-state=buffering] > span::before { animation:none; }
      }
      dialog[data-action=native] .cameraControls:has(.setupCamera) button.play.refill {
        background:var(--secondary-background-color,#8882); color:var(--primary-text-color); }
      dialog .view .receiverHint button.setupCamera { display:flex; align-items:center; justify-content:center;
        min-height:44px; gap:8px; padding:8px 12px; margin:10px 0; border-radius:10px; font-weight:600;
        color:white; background:#096d87; }
      .receiverHint button.setupCamera svg { width:18px; flex:none; }
      .receiverHint a { display:flex; width:fit-content; align-items:center; gap:8px; min-height:44px;
        color:var(--primary-color,#1688ab); font-weight:600; }
      .receiverHint a::after { content:"↗"; }
      :host([data-workspace=native]) dialog .view { container-type:inline-size; }
      @container(min-width:480px) {
        .cameraControls { display:grid; grid-template-columns:1fr auto; column-gap:18px; align-items:center; }
        .cameraControls p { grid-column:1; }
        dialog .view .cameraControls button.play { grid-area:1/2/3/3; margin-top:0; padding:0 16px; }
        .cameraControls>div:not(:first-child),.cameraControls .chooseModel { grid-column:1/-1; }
      }
      dialog[data-action=native] section div svg { color:var(--primary-color,#1688ab); width:20px; }
      dialog[data-action=native] section p { margin:7px 0 4px; line-height:1.45; }
      dialog[data-action=native] button.play:not([hidden]) { display:flex; justify-content:center; align-items:center;
        min-height:44px; gap:9px; font-weight:600; border-radius:12px; color:white; background:#096d87; }
      dialog[data-action=native] button.play[hidden] { display:none; }
      dialog[data-action=native] button.play svg { width:20px; }
      .actions .camera { background:color-mix(in srgb,var(--primary-color,#1688ab) 12%,transparent); }
      dialog.full header { padding-top:max(8px,env(safe-area-inset-top)); }
      dialog[data-action=live] .view, dialog[data-action=zoom] .view {
        display:grid; place-items:center; min-height:0; flex:1 1 auto; padding:0; }
      dialog[data-action=live] .view > *, dialog img { display:block; width:100%; max-height:80dvh; object-fit:contain; }
      dialog[data-action=live] p { padding:14px; box-sizing:border-box; }
      dialog[data-action=model] .view { text-align:center; }
      dialog[data-action=model] .view svg { width:min(100%,320px); height:auto; }
      dialog[data-action=model] .view b { display:block; font-size:1.2rem; }
      dialog[data-action=model] p { margin:6px 0; }
      .identity { flex-wrap:nowrap; gap:10px; }
      .identity strong { min-width:0; }
      .identity .status { flex:none; max-width:42%; overflow-wrap:anywhere; }
      .identity svg { width:36px; height:36px; padding:6px; border-radius:14px; stroke-width:1.25;
        background:color-mix(in srgb,var(--primary-color,#1688ab) 12%,transparent); }
      .identity svg path + path, .metrics svg, summary svg:first-child, .profile li svg {
        color:var(--primary-color,#1688ab); }
      .metrics dt, .profile dt, footer span, .profile li, summary { display:flex; align-items:center;
        gap:6px; overflow-wrap:anywhere; }
      .metrics dd { font-size:1.06rem; font-weight:600; }
      footer span { min-width:0; }
      footer .connected svg, .profile .yes { color:var(--success-color,#279565); }
      .profile .equipment { padding:12px; border-radius:12px; gap:14px 10px;
        grid-template-columns:repeat(auto-fit,minmax(min(114px,100%),1fr));
        background:color-mix(in srgb,var(--primary-color,#1688ab) 6%,transparent); }
      .equipment dd { font-size:.86rem; }
      .equipment dt { font-size:.81rem; gap:4px; }
      .equipment dt svg { width:16px; height:16px; }
      .equipment dd svg { width:16px; height:16px; margin-right:3px; border-radius:50%;
        background:color-mix(in srgb,currentColor 12%,transparent); stroke-width:2.4; }
      .equipment dd .unknown, .equipment dd .no { color:var(--secondary-text-color); }
      .profile li svg { width:16px; height:16px; }
      summary { cursor:pointer; min-height:44px; list-style:none; gap:10px; font-size:.94rem; font-weight:500; }
      summary::-webkit-details-marker { display:none; }
      summary:focus-visible { outline:2px solid var(--primary-color,#1688ab); outline-offset:2px; border-radius:4px; }
      summary .arrow { margin-left:auto; }
      details[open] summary .arrow { transform:rotate(180deg); }
      :host([data-workspace]) { display:block; min-width:0; }
      :host([data-workspace]) ha-card { display:none; }
      :host([data-workspace]) dialog:not(.full) { display:flex; position:relative; inset:auto; width:100%;
        box-sizing:border-box; max-width:100%; max-height:none; margin:0; box-shadow:none; border-radius:16px; }
      :host([data-workspace]) dialog.full { position:fixed; z-index:20; inset:0; }
      :host([data-workspace]) dialog header { min-height:44px; padding:8px 18px; }
      :host([data-workspace]) dialog header strong { font-size:1.04rem; }
      :host([data-workspace]) dialog header button.close,
      :host([data-workspace=reel]) dialog header,
      :host([data-workspace=files]) dialog:has(.fileTabs) header { display:none; }
      :host([data-workspace]) dialog.full { background:var(--ha-card-background); }
      :host([data-workspace]) dialog[data-action=native].full .screen { min-height:0; }
      :host([data-workspace]) dialog .library { padding-block:14px 20px; }
      :host([data-settings]) dialog .inventory { padding:0 0 6px;max-height:none;overflow:visible; }
      :host([data-settings]) dialog .inventory .fileTabs button {flex-direction:column;padding:8px 2px;font-size:.84rem;}
      :host([data-settings]) dialog .inventory h3 {margin:18px 0 8px;font-size:1rem;}
      :host([data-settings]) dialog .inventory .rollRow {grid-template-columns:42px minmax(0,1fr) auto;gap:8px;padding:10px 6px;}
      :host([data-settings]) dialog .inventory .rollStat {padding:10px 12px;}
      :host([data-settings]) dialog .inventory form label {padding:6px 0;}
      :host([data-settings]) dialog .inventory form input {box-sizing:border-box;min-height:44px;}
      :host([data-settings]) dialog .inventory button.primary {background:var(--primary-color);color:var(--ha-card-background);}
      :host([data-settings]) dialog .inventory .rollRow small {text-wrap:pretty;}
      :host([data-workspace]) dialog[data-action=history] .view { padding-top:8px; }
      :host([data-detail]) .actions { display:none; }
      :host([data-detail]) { display:block; container-type:inline-size; }
      :host([data-detail]) ha-card { background:none; box-shadow:none; padding:0; border:0; }
      .printerDesk,.rackRow,.infoRow { display:grid; gap:16px; align-items:start; min-width:0; }
      :host([data-hide~="preview"]) .printerDesk {grid-template-columns:minmax(0,1fr);}
      :host([data-hide~="preview"][data-hide~="shortcuts"]) .printerDesk>slot,
      :host([data-hide~="hardware"]) .overviewBox>details.equipment,
      :host([data-hide~="spools"]) .rackRow,
      :host([data-hide~="info"]) .infoRow {display:none;}
      .printerDesk { grid-template-columns:minmax(0,1.12fr) minmax(0,1fr); }
      .rackRow,.infoRow { grid-column:1/-1; grid-template-columns:minmax(0,1fr); }
      .infoRow { grid-template-columns:repeat(auto-fit,minmax(min(100%,395px),1fr)); }
      .flowLine {display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:.88rem;}
      .flowLine span {display:flex;align-items:center;gap:6px;}
      .flowLine svg {width:20px;height:20px;color:var(--primary-color);}
      .flowLine button {margin-inline-start:auto;display:flex;align-items:center;gap:6px;min-height:44px;
        padding:6px 12px;border:0;border-radius:10px;background:var(--secondary-background-color);color:inherit;cursor:pointer;}
      .rackRow:empty { display:none; }
      .overviewBox,.rackRow>section,.infoRow>details {
        margin:0; min-width:0; padding:16px; border:1px solid var(--divider-color);
        border-radius:17px; background:var(--ha-card-background); box-shadow:var(--shadow); }
      .infoRow>details { padding:5px 16px; }
      .infoRow>details[open] { padding-bottom:16px; }
      .infoRow>details:only-child { grid-column:1/-1; }
      .rackRow .conditions { margin:0 0 0 auto; font-size:.8rem; }
      .rackRow .slots { gap:12px; }
      .rackRow .slot { background:var(--secondary-background-color); display:grid; grid-template-columns:auto minmax(0,1fr);
        align-content:center; align-items:center; padding:8px; min-height:82px; box-sizing:border-box; }
      .rackRow .spool { grid-area:1/1/7/2; width:54px; margin:4px 8px; }
      .rackRow .slot>:not(.spool) { grid-column:2; }
      @container(max-width:820px) {
        .printerDesk,.rackRow,.infoRow { grid-template-columns:minmax(0,1fr); gap:12px; }
        .rackRow .slot { display:block; padding:7px 1px 5px; }
        .rackRow .spool { margin:0 auto 6px; width:min(94%,62px); }
        .rackRow .slots { gap:5px; }
        .overviewBox,.rackRow>section { padding:12px; }
      }
      :host([data-arrangement=stack]) .printerDesk {grid-template-columns:minmax(0,1fr);}
      :host([data-arrangement=status]) .overviewBox {order:-1;}
      :host([data-density=large]) .metrics>div dd {font-size:1.45rem;}
      :host([data-density=compact]) .overviewBox .metrics>div {padding:6px;}
      .haLinks:not(:empty) {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(126px,100%),1fr));gap:7px;margin:12px 0;}
      .haLinks button {display:grid;grid-template-columns:20px auto;gap:3px 7px;text-align:start;padding:9px;min-height:48px;
        border:1px solid var(--divider-color);border-radius:11px;background:transparent;color:inherit;cursor:pointer;overflow-wrap:anywhere;}
      .haLinks svg {grid-row:span 2;align-self:center;}
      .haLinks small {color:var(--secondary-text-color);}
      .haLinks .activeLink {color:var(--primary-color);}
      :host([data-detail]) .identity .model { width:60px; }
      :host([data-detail]) .metrics { gap:7px; grid-template-columns:repeat(auto-fit,minmax(min(116px,100%),1fr)); }
      :host([data-detail]) .metrics>div { padding:10px; border-radius:12px; background:var(--secondary-background-color,#8881); }
      :host([data-detail]) .metrics dd { margin:5px 0 0; }
      :host([data-detail]) .hardwareGrid { grid-template-columns:repeat(auto-fit,minmax(min(236px,100%),1fr)); }
      :host([data-detail]) .equipment .hardware { border:0; margin-top:4px; }
      :host([data-detail]) .equipment .hardware h4:first-child { display:none; }
      details dl { margin-top:8px; grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr)); }
    `;
    const shell = document.createElement("ha-card");
    const guideOpen = root.querySelector("details.guide")?.open === true;
    const equipmentOpen = root.querySelector("details.equipment")?.open === true;
    const detail=this.hasAttribute("data-detail");
    const expanded = root.querySelector("details.connection")?.open === true;
    const profileOpen = root.querySelector("details.profile")?.open === true;
    const focused = root.activeElement?.closest("details")?.className;
    const focusButton = root.activeElement?.closest("ha-card button")?.className;
    if (this.modal) {
      root.querySelector("style").replaceWith(style);
      root.querySelector("ha-card").replaceWith(shell);
    } else root.replaceChildren(style, shell);
    const desk=detail?add(shell,"div"):null;
    if(desk){
      desk.className="printerDesk";
      add(desk,"slot").name="preview";
    }
    const card=desk?add(desk,"div"):shell;
    if(desk) card.className="overviewBox";
    if (!state?.attributes?.anyprinthub) {
      add(card, "span", tr("Kein AnyPrintHub-Drucker verfügbar", "No AnyPrintHub printer available"));
      return;
    }
    const a = state.attributes;
    const on = state.state === "online";
    const head = add(card, "header");
    head.className = "identity";
    const device = a.device_profile;
    const resin=device?.technology==="resin";
    if (device && !device.conflict && Object.hasOwn(models, device.model)) {
      const title = tr("Druckeransicht", "Printer view");
      const model = iconButton(head, "cube", title + " · " + device.model, () => {
        const view = this.openView("model", title, tr);
        view.append(printerArt(device));
        add(view, "b", device.model);
        add(view, "p", [device.technology === "fdm" ? "FDM" : "Resin / LCD",
          device.firmware && "Firmware " + device.firmware].filter(Boolean).join(" · "));
        if (on && device.slots) add(view,"p",device.slots + tr(" Materialplätze"," material slots"));
      });
      model.className = "model";
      model.replaceChildren(printerArt(device));
    } else head.append(icon("cube"));
    const name = add(head,"div");
    name.className = "name";
    const display=this.config.display||{};
    add(name, "strong", display.alias||printerTitle(a));
    if(display.alias && display.alias!==printerTitle(a))add(name,"small",printerTitle(a));
    if(resin) add(name,"small",tr("Harzdruck · LCD","Resin · LCD"));
    if(device?.observation_only) add(name,"small",tr("Nur Anzeige","Monitoring only"));
    const status = on ? "Online" : state.state === "offline" ? "Offline" : tr("Nicht verfügbar", "Unavailable");
    add(head, "span", status).className = on ? "status online" : "status";
    if(detail){
      const links=add(card,"div");links.className="haLinks";
      for(const [domain,glyph,text] of [["switch","plug",tr("Steckdose","Power")],["light","light",tr("Licht","Light")],
        ["camera","camera",tr("Externe Kamera","External camera")]]){
        const id=display[domain];
        if(!id || !id.startsWith(domain+"."))continue;
        const el=add(links,"button"), s=this.source.states[id];
        el.append(icon(glyph));add(el,"span",text);
        el.disabled=!s || s.state==="unavailable";
        const status=add(el,"small",el.disabled?tr("Nicht verfügbar","Unavailable"):domain==="camera"?tr("Öffnen","Open"):
          s.state==="on"?tr("An","On"):s.state==="off"?tr("Aus","Off"):"—");
        status.className=s?.state==="on"?"activeLink":"";
        el.title=s?.attributes.friendly_name||text;
        el.onclick=()=>this.dispatchEvent(new CustomEvent("hass-more-info",{detail:{entityId:id},bubbles:true,composed:true}));
      }
    }
    const number = new Intl.NumberFormat(german(this.source) ? "de" : "en", {maximumFractionDigits: 2});
    const states = jobLabels(tr);
    const phase = Object.hasOwn(states, a.job_phase) ? states[a.job_phase] :
      Object.hasOwn(states, a.job_state) ? states[a.job_state] : null;
    const terminal = ["finished","cancelled","failed"].includes(a.job_state);
    const active = !terminal && (phase || Number.isFinite(a.progress));
    if (on && active) {
      const row = add(card, "section");
      row.className = "run";
      const url = preview?.attributes?.entity_picture;
      if (url?.startsWith("/api/image_proxy/" + imageId + "?") && !["unknown","unavailable"].includes(preview.state)) {
        const title = tr("Druckvorschau", "Print preview");
        const src = url + "&v=" + encodeURIComponent(preview.state);
        const zoom = iconButton(row,"expand",title,() => {
          const body = this.openView("zoom", title, tr);
          const full = add(body,"img");
          full.alt = title;
          full.src = src;
        });
        zoom.className = "zoom";
        const img = add(zoom,"img");
        img.alt = "";
        img.onerror = () => zoom.remove();
        img.src = src;
      }
      if (a.job_name) add(row, "h3", a.job_name).dir = "auto";
      const job = add(row, "div");
      job.className = "job";
      let detail=phase || tr("Fortschritt","Progress");
      const wb=a.workbench || {};
      if (["hotbed_heating","nozzle_heating"].includes(a.job_phase)) {
        const bed=a.job_phase==="hotbed_heating";
        const now=bed?a.bed_temperature:a.nozzle_temperature;
        const goal=Number(wb.phase_target || (bed?a.target_bed_temperature:a.target_nozzle_temperature));
        if (Number.isFinite(now) && goal>0) detail+=" · "+number.format(now)+" / "+number.format(goal)+" °C";
      }
      if (a.job_phase?.includes("filament")) {
        if (wb.unit_no!=null) detail+=" · "+tr("Einheit ","Unit ")+wb.unit_no;
        if (wb.channel_no!=null) detail+=" · "+tr("Kanal ","Channel ")+wb.channel_no;
      }
      add(job,"span",detail).className="phase";
      if (Number.isFinite(a.progress)) {
        add(job, "b", number.format(a.progress) + " %");
        const bar = add(row, "progress");
        bar.max = 100;
        bar.value = a.progress;
        bar.setAttribute("aria-label", tr("Druckfortschritt", "Print progress"));
      }
      if (wb.part_skip && a.hardware_control?.printing && a.mqtt_subscribed && this.source.user?.is_admin) {
        const label=tr("Objekte überspringen","Skip objects");
        const pick=iconButton(row,"cube",label,()=>this.partDialog(tr));
        pick.className="partOpen";
        pick.append(label);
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
      const source={slicer:"Slicer",progress:tr("Fortschritt","Progress"),converted:tr("Umgerechnet","Converted")}[a.job_eta_source];
      if (valid(a.job_time_remaining)) timing.push([tr("Verbleibend", "Remaining")+(source?" · "+source:""),
        (source?"≈ ":"")+duration(a.job_time_remaining)]);
      if (a.job_state !== "paused" && a.job_eta && Number.isFinite(Date.parse(a.job_eta))) {
        const eta = new Date(a.job_eta);
        const locale = german(this.source) ? "de-DE" : "en-US";
        const opts = {timeZone:this.source.config?.time_zone};
        const day = new Intl.DateTimeFormat(locale, {...opts, day:"numeric",month:"short",year:"numeric"});
        const otherDay = day.format(eta) !== day.format(new Date());
        const fmt = new Intl.DateTimeFormat(locale, {...opts, hour:"2-digit", minute:"2-digit",
          ...(otherDay ? {day:"numeric", month:"short"} : {})});
        timing.push([tr("Fertig um", "Est. finish"), (source?"≈ ":"")+fmt.format(eta)]);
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
      if (resin) {
        motion.length=0;
        const precision=new Intl.NumberFormat(this.source.language,{maximumFractionDigits:3});
        const exposure=add(card,"section");
        exposure.className="exposure";
        const title=add(exposure,"strong",tr("Belichtungsprofil","Exposure profile"));
        title.prepend(icon("vat"));
        const fields=add(exposure,"div");
        const metric=(title,value)=>{
          const field=add(fields,"div");
          add(field,"small",title);add(field,"b",value);
        };
        for(const [key,de,en] of [["job_on_time","Normalbelichtung","Normal exposure"],
          ["job_off_time","Belichtungspause","Light-off time"],["job_bottom_time","Bodenbelichtung","Bottom exposure"],
          ["job_bottom_layers","Bodenschichten","Bottom layers"],["resin_ml","Harzbedarf","Resin volume"]]) {
          if(valid(a[key])) metric(tr(de,en),precision.format(a[key])+(key==="resin_ml"?" ml":key.endsWith("time")?" s":""));
        }
        const changes=a.hardware_control?.feedback;
        if(changes && ["on_time","off_time","bottom_time","bottom_layers"].includes(changes.action)) {
          add(exposure,"small",changes.status==="confirmed"?tr("Wert bestätigt","Value confirmed"):
            changes.status==="waiting"?tr("Warte auf Rückmeldung …","Waiting for feedback …"):
            tr("Änderung nicht bestätigt. Bitte am Gerät prüfen.","Change unconfirmed. Check printer."));
        }
        if(!fields.childElementCount) add(exposure,"small",tr("Noch keine Belichtungswerte gemeldet.","No exposure settings reported yet."));
        for (const [key, de, en] of [
          ["job_model_height","Modellhöhe","Model height"], ["job_z_thick","Schichtdicke","Layer thickness"],
          ["job_anti_alias_count","Kantenglättung","Anti-aliasing"], ["job_z_up_height","Hubhöhe","Lift height"],
          ["job_z_up_speed","Hubgeschwindigkeit","Lift speed"], ["job_z_down_speed","Absenkgeschwindigkeit","Retract speed"]
        ]) {
          if (valid(a[key])) motion.push([tr(de,en), [precision.format(a[key]),a[key+"_unit"]].filter(Boolean).join(" ")]);
        }
      }
      show(motion, "motion");
    } else if (on) {
      const last = terminal ? a.job_state : a.last_job_result;
      if (a.work_state === "free" || a.work_state === "busy") {
        add(name, "small", a.work_state === "free" ? tr("Leerlauf", "Idle") : tr("Beschäftigt", "Busy"));
      }
      if (Object.hasOwn(states, last)) {
        add(card, "div", tr("Letzter Druck · ", "Last print · ") + states[last]).className = "previous";
      }
    }
    if (device) {
      const actions = add(card,"div");
      actions.className = "actions";
      const action = (symbol, text, callback) => {
        const button = iconButton(actions, symbol, text, callback);
        button.append(document.createTextNode(text));
      };
      const native = on && a.native_camera?.revision && this.source.user?.is_admin === true;
      if (native) action("camera",tr("Druckerkamera","Printer camera"),() => this.nativeView(tr,device,a.native_camera));
      if (/^camera\.[a-z0-9_]+$/.test(camera))
        action("live", native ? tr("HA-Kamera","HA camera") : tr("Livebild","Live view"), () => this.liveView(tr));
      if (!resin && !device?.observation_only && this.source.user?.is_admin !== false)
        action("files", tr("Dateien","Files"), () => this.fileView(tr));
      if (device.technology==="fdm" && this.source.user?.is_admin!==false)
        action("reel",tr("Spulen","Spools"),()=>this.spoolView(tr));
      action("history", tr("Druckverlauf", "Print history"), () => this.historyView(tr, states, number));
    }
    if (focusButton && ["model","zoom","history","live","camera","files","reel"].includes(focusButton))
      card.querySelector("button."+focusButton)?.focus({preventScroll:true});
    const groups = on && !resin ? a.filament : null;
    if (on) {
      const metrics = [
        ["nozzle_temperature", "Düse", "Nozzle"], ["bed_temperature", "Druckbett", "Bed"],
        ["ace_temperature", "ACE 1 · Temperatur", "ACE 1 · Temperature"],
        ["ace_humidity", "ACE 1 · Feuchte", "ACE 1 · Humidity"],
        ["secondary_ace_temperature", "ACE 2 · Temperatur", "ACE 2 · Temperature"],
        ["secondary_ace_humidity", "ACE 2 · Feuchte", "ACE 2 · Humidity"],
        ["print_count", "Drucke", "Prints"], ["total_print_time", "Druckzeit", "Print time"],
        ["total_material_used", "Material", "Material"], ["nozzle_diameter", "Durchmesser", "Diameter"]
      ].filter(([key]) => Number.isFinite(a[key]) && !display.hidden?.includes(key)
        && (!resin || ["print_count","total_print_time","total_material_used"].includes(key))
        && (display.colors?.[key] || (active && !detail) || (!active && a.work_state !== "free")
            || !["print_count","total_print_time","total_material_used"].includes(key))
        && !(key.startsWith("ace_") && groups?.ace_spools)
        && !(key.startsWith("secondary_ace_") && groups?.secondary_ace_spools));
      if (metrics.length) {
        const grid = add(card, "dl");
        grid.className = "metrics";
        const symbols = {nozzle_temperature:"nozzle",bed_temperature:"bed",print_count:"cube",
          total_print_time:"clock",total_material_used:"reel",nozzle_diameter:"nozzle"};
        for (const [key, de, en] of metrics) {
          const metric = add(grid, "div");
          add(metric, "dt", tr(de, en)).prepend(icon(symbols[key] ||
            (key.endsWith("humidity") ? "humidity" : "temperature")));
          const hours = key === "total_print_time" && a[key + "_unit"] === "s";
          const value = hours ? a[key] / 3600 : a[key];
          const unit = hours ? "h" : a[key + "_unit"] || "";
          const target = a["target_" + key];
          const heating = (key === "nozzle_temperature" || key === "bed_temperature")
            && Number.isFinite(target) && target > 0 && a["target_" + key + "_unit"] === unit;
          const fahrenheit=display.temp==="F" && ["nozzle_temperature","bed_temperature"].includes(key) && unit==="°C";
          const format=v=>number.format(display.round && unit==="°C"?Math.round(fahrenheit?v*1.8+32:v):fahrenheit?v*1.8+32:v);
          if(/^#[a-f0-9]{6}$/i.test(display.colors?.[key])) {
            metric.style.borderInlineStart="4px solid "+display.colors[key];
            metric.style.paddingInlineStart="8px";
          }
          if([90,100,110,125].includes(display.scale))metric.style.fontSize=display.scale+"%";
          const formatted = format(value) + (heating ? " → " + format(target) : "");
          const reading=add(metric, "dd", (formatted + " " + (fahrenheit?"°F":unit)).trim());
          if(metric.style.fontSize)reading.style.fontSize="1.08em";
        }
      }
    }
    if (on && !active && a.work_state === "free") {
      const summary = [];
      if (!display.colors?.print_count && !display.hidden?.includes("print_count") && Number.isFinite(a.print_count)) summary.push(number.format(a.print_count) + tr(" Drucke", " prints"));
      if (!display.colors?.total_print_time && !display.hidden?.includes("total_print_time") && Number.isFinite(a.total_print_time) && a.total_print_time_unit === "s")
        summary.push(number.format(a.total_print_time / 3600) + " h");
      if (!display.colors?.total_material_used && !display.hidden?.includes("total_material_used") && Number.isFinite(a.total_material_used) && a.total_material_used_unit === "kg")
        summary.push(number.format(a.total_material_used) + " kg");
      if (summary.length) add(card, "section", summary.join(" · ")).className = "previous";
    }
    if (on) {
      this.workbenchSection(card,a,tr,active);
      if(!resin && !device?.observation_only) {
        this.assistantSection(card,a,tr,guideOpen);
        this.hardwareSection(card,a,tr);
      }
      const rack=desk?add(desk,"div"):card;
      if(desk) rack.className="rackRow";
      if(desk && groups && Object.values(groups).some(g=>g?.spool_info?.length)){
        const flow=add(rack,"div");flow.className="flowLine";
        const fed=Object.values(groups).flatMap(g=>g.spool_info||[]).filter(s=>s.fed && s.spool_loaded && !s.reserved_by_ace);
        const inlet=add(flow,"span");
        inlet.append(icon("reel"),fed.length===1?tr("Eingezogen · Slot ","Fed · Slot ")+fed[0].display_slot:
          tr("Zufuhr unbekannt","Feed unknown"));
        add(flow,"b","→");
        const sensor=a.workbench?.filament;
        add(flow,"span").append(icon("nozzle"),tr("Extruder · ","Extruder · ")+
          (sensor==="on"?tr("Filament erkannt","Filament detected"):sensor==="off"?tr("Kein Filament","No filament"):tr("Unbekannt","Unknown")));
        if(this.source.user?.is_admin && this.source.callWS && a.mqtt_ready){
          const title=tr("Spulen aktualisieren","Refresh spools");
          const refresh=iconButton(flow,"refill",title,async()=>{
            refresh.disabled=true;
            try {
              await this.source.callWS({type:"anyprinthub/assistant",action:"refresh_material",entity_id:this.config.entity});
              refresh.lastChild.textContent=tr("Status angefragt","Status requested");
            } catch {refresh.lastChild.textContent=tr("Später erneut versuchen","Retry later");}
            refresh.disabled=false;
          });
          refresh.append(title);
        }
      }
      const boxSections = {};
      for (const [key, box] of [["material_rack_spools", 0], ["ace_spools", 1], ["secondary_ace_spools", 2]]) {
        const group = groups?.[key];
        if (!Array.isArray(group?.spool_info) || !group.spool_info.length) continue;
        const slots = group.spool_info.slice(0, 4);
        const section = add(rack, "section");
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
          if (conditions.length) add(desk?heading:section, "div", conditions.join(" · ")).className = "conditions";
        }
        const actions = box && group.source === "ace" && group.box_id === box-1 && a.ace_control?.boxes?.[box-1];
        const tray = add(section, "div");
        tray.className = "slots";
        tray.setAttribute("role", "list");
        tray.setAttribute("aria-label", name);
        for (const s of slots) {
          if (!s || typeof s !== "object") continue;
          const mode = s.reserved_by_ace ? "link" : s.spool_loaded === true ? "full"
            : s.spool_loaded === false ? "empty" : "unknown";
          const profile=a.workbench?.slot_profiles?.[(box-1)+"/"+s.local_slot];
          const aligned=profile && profile.material===s.material_type && String(profile.color)===String(s.color);
          const editor=aligned && admin && mode==="full" && group.box_id===box-1 &&
            (group.source==="internal" || group.source==="ace" && a.device_profile?.model==="Kobra X");
          const clickable = editor || actions && mode === "full" &&
            ["edit","feed","finish","retract"].some(k => actions[k]?.includes(s.local_slot));
          const cell = add(tray,"div");
          cell.setAttribute("role","listitem");
          const tile = clickable ? add(cell,"button") : cell;
          if (clickable) {
            tile.dataset.ace = box+"-"+s.local_slot;
            tile.type = "button";
            tile.onclick = () => editor?this.materialDialog(box-1,s,tr):this.aceDialog(box-1,group,s,"slot",tr);
          }
          tile.className = "slot " + mode + (s === fed ? " fed" : "");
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
              coil.style.setProperty("--filament", aligned?threadPaint(profile.colors,profile.icon):"rgb(" + rgb + ")");
              text.push("RGB " + rgb);
            } else {
              text.push(tr("Farbe unbekannt", "Color unknown"));
            }
            const color=aligned && profile.colors.length>1 ? tr("Farbverlauf","Gradient") :
              aligned && profile.colors[0][3]===0 ? tr("Transparent","Transparent") : filamentColor(s.color,tr);
            add(tile,"small",color);
            text.push(color);
            const tracked=Number.isFinite(s.remaining_g) && s.capacity_g>0;
            if(tracked) {
              const amount=(s.estimated?"≈ ":"")+number.format(s.remaining_g)+" g";
              add(tile,"small",amount).className=s.low?"rollLow":"";
              text.push(amount);
              if(s.low) text.push(tr("Wenig Material","Running low"));
            }
            const fill = tracked?100*s.remaining_g/s.capacity_g:s.consumables_percent;
            if (Number.isFinite(fill) && fill >= 0 && fill <= 100) {
              wheel.style.setProperty("--fill", fill + "%");
              wheel.classList.add("measured");
              if(!tracked) add(tile, "small", number.format(fill) + " %");
              text.push(tr("Füllstand ", "Fill level ") + number.format(fill) + " %");
            }
          }
          if (actions && mode==="full") {
            const bay=add(tile,"small",tr("Fach ","Bay ")+s.local_slot);
            bay.className="bay";
            if(s.low || s===fed || clickable) bay.prepend(icon(s.low?"reel":s===fed?"yes":"color"));
            if(s.low) bay.classList.add("rollLow");
          }
          if (s === fed) text.push(tr("Eingezogen", "Fed"));
          if (mode !== "link") text.splice(1, 0, "Slot " + s.display_slot);
          tile.title = text.join(" · ");
          tile.setAttribute("aria-label", tile.title);
        }
        if (actions) {
          const tools = add(section,"div");
          tools.className = "aceTools";
          tools.dataset.unit = box-1;
          const controlButton = (mode,key,label,enabled) => {
            const b = iconButton(tools,key,name+" · "+label,() => this.aceDialog(box-1,group,null,mode,tr));
            b.append(document.createTextNode(label));
            b.disabled = !enabled;
            return b;
          };
          const active = a[(box === 1 ? "" : "secondary_")+"dry_status_is_drying"];
          if (typeof active === "boolean") {
            if (active) controlButton("stop","stop",tr("Stoppen","Stop drying"),actions.stop);
            else controlButton("dry","bed",tr("Trocknen","Dry"),actions.dry);
          }
          if (typeof group.auto_feed === "boolean") {
            const label = tr("Nachfüllen","Refill")+" · "+(group.auto_feed ? tr("An","On") : tr("Aus","Off"));
            const toggle = controlButton("refill","refill",label,actions.refill);
            toggle.setAttribute("role","switch");
            toggle.setAttribute("aria-checked",String(group.auto_feed));
          }
          const fb=a.ace_control.feedback;
          if(fb?.box===box-1 && fb.slot){
            const name={feed:tr("Einzug","Feed"),finish:tr("Abschluss","Finish"),retract:tr("Rückzug","Retract"),edit:tr("Material","Material")}[fb.action];
            const state={waiting:tr("Ausstehend","Pending"),confirmed:tr("Bestätigt","Confirmed"),
              accepted:tr("An Cloud gesendet","Sent to cloud"),unconfirmed:tr("Am Gerät prüfen","Check printer")}[fb.status];
            const line=add(section,"div",tr("Fach ","Bay ")+fb.slot+" · "+name+" · "+state);
            line.className="aceFeedback";line.setAttribute("role","status");
            line.prepend(icon(fb.status==="confirmed"?"yes":fb.status==="waiting"?"clock":"reel"));
          }
          const note = actions.finish ? tr("Einzug am Gerät prüfen und abschließen.","Check and finish feeding at the printer.") :
            a.ace_control.waiting === box-1 ? tr("Warte auf Gerätemeldung …","Waiting for device report …") :
            a.ace_control.unconfirmed === box-1 ? tr("Keine Bestätigung. Zustand am Gerät prüfen.","Unconfirmed. Check the device.") :
            !a.ace_control.idle ? tr("Drucker beschäftigt. Änderungen gesperrt.","Printer busy. Changes locked.") :
            (actions.feed || actions.edit || actions.retract) ? tr("Spule antippen für Optionen","Tap a spool for options") : "";
          if (note) add(section,"div",note).className = "aceNote";
          const finish = slots.find(s => actions.finish?.includes(s.local_slot));
          if (finish) {
            const label = tr("Einzug abschließen","Finish feeding")+" · Slot "+finish.display_slot;
            const b = iconButton(tools,"yes",label,() => this.aceDialog(box-1,group,finish,"slot",tr));
            b.append(document.createTextNode(label));
            b.style.gridColumn = "1/-1";
          }
        }
      }
      for (const [prefix, box] of [["dry_status_", 1], ["secondary_dry_status_", 2]]) {
        const active = a[prefix + "is_drying"];
        if (typeof active !== "boolean") continue;
        const row = add(boxSections[box] || rack, "section");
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
        const total=a[prefix+"total_duration"];
        if(Number.isInteger(total) && total>0) {
          const label=tr("Gesamtdauer","Total duration");
          add(row,"small",label+" · "+Math.floor(total/60)+" h "+(total%60)+" min");
          if(Number.isInteger(minutes) && minutes>=0 && minutes<=total) {
            const bar=add(row,"progress");
            bar.max=total; bar.value=total-minutes;
            bar.style.cssText="display:block;width:100%;margin-top:6px;accent-color:var(--primary-color)";
            bar.setAttribute("aria-label",tr("Trocknungsfortschritt","Drying progress"));
          }
        }
      }
    }
    if(detail && on) {
      const hardware=card.querySelector(".hardware");
      if(hardware && !active){
        const equipment=add(card,"details");
        equipment.className="equipment";
        equipment.open=equipmentOpen;
        const summary=add(equipment,"summary",tr("Hardware & Licht","Hardware & lighting"));
        summary.prepend(icon("nozzle"));
        summary.append(icon("arrow"));
        equipment.append(hardware);
      }
    }
    const footer = add(card, "footer");
    const connected = tr("verbunden", "connected");
    const issues = {
      disabled: tr("aus", "off"), connecting: tr("Verbindungsaufbau", "connecting"),
      idle: tr("Warte auf Aktivität", "waiting for activity"),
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
    const connection = (name, symbol, ready, status) => {
      const row = add(footer, "span", name + " · " + (ready ? connected : issues[status] || missing));
      row.prepend(icon(symbol));
      if (ready) row.className = "connected";
    };
    connection("Cloud", "cloud", a.cloud_status === "connected", a.cloud_status);
    connection("MQTT", "signal", a.mqtt_ready === true && a.mqtt_status === "ready", a.mqtt_status);
    const disclosure = (panel, symbol, title) => {
      const summary = add(panel, "summary", title);
      summary.prepend(icon(symbol));
      summary.append(icon("arrow"));
    };
    const info=desk?add(desk,"div"):card;
    if(desk) info.className="infoRow";
    const profile = a.device_profile;
    if (profile) {
      const panel = add(info, "details");
      panel.className = "profile";
      panel.open = profileOpen;
      disclosure(panel, "info", tr("Geräteinformationen", "Device information"));
      const facts = add(panel, "dl");
      const unknown = tr("Unbekannt", "Unknown");
      let equipment;
      const fact = (name, value, symbol, state) => {
        if (symbol && !equipment) {
          equipment = add(panel, "dl");
          equipment.className = "equipment";
        }
        const cell = add(symbol ? equipment : facts, "div");
        const title = add(cell, "dt", name);
        if (symbol) title.prepend(icon(symbol));
        const result = add(cell, "dd", value ?? unknown);
        if (state) result.prepend(icon(state));
      };
      fact(tr("Modell", "Model"), profile.model);
      fact(tr("Modellnummer", "Model number"), profile.model_id);
      fact(tr("Druckverfahren", "Technology"), profile.technology === "fdm" ? "FDM" :
        profile.technology === "resin" ? "Resin / LCD" : unknown);
      fact("Firmware", profile.firmware);
      const w=a.workbench;
      if (on && w?.v5) {
        if ([w.size_x,w.size_y,w.size_z].every(Number.isFinite))
          fact(tr("Bauraum","Build volume"),[w.size_x,w.size_y,w.size_z].join(" × ")+" mm","cube");
        if (w.update && !w.firmware?.printer) fact("Firmware",tr("Update verfügbar","Update available"),"up");
        if (w.diameter && !a.nozzle_diameter) fact(tr("Düsendurchmesser","Nozzle diameter"),
          number.format(w.diameter)+" mm","nozzle");
        if (Number.isFinite(w.curr_chamber_temp)) fact(tr("Bauraumtemperatur","Chamber temperature"),
          number.format(w.curr_chamber_temp)+" °C","temperature");
        if (w.part_skip) fact(tr("Objekte überspringen","Skip objects"),tr("Vom Modell gemeldet","Advertised"),"cube");
        if (w.profiles?.nozzle_selection) fact(tr("Düsenprofile","Nozzle profiles"),String(w.profiles.nozzle_selection),"nozzle");
        if (w.profiles?.build_plate_selection) fact(tr("Druckplatten","Build plates"),String(w.profiles.build_plate_selection),"bed");
      }
      if (profile.conflict) {
        add(panel,"div",tr("Widersprüchliche Gerätedaten", "Conflicting device data")).className = "note";
      }
      if (on && profile.online) {
        const accessory = (title, symbol, value) => {
          const state = value === true ? "yes" : value === false ? "no" : "unknown";
          fact(title, {yes:tr("Erkannt","Detected"), no:tr("Nicht angeschlossen","Disconnected"), unknown}[state],
            symbol, state);
        };
        if (Object.hasOwn(plates,a.build_plate_type)) fact(tr("Druckplatte","Build plate"),tr(...plates[a.build_plate_type]),"bed");
        if (a.nozzle_material === "brass" || a.nozzle_material === "hardened_steel")
          fact(tr("Düsenmaterial","Nozzle material"),a.nozzle_material === "brass"
            ? tr("Messing","Brass") : tr("Gehärteter Stahl","Hardened steel"),"nozzle");
        if (Number.isInteger(profile.slots)) fact(tr("Materialplätze","Material slots"), profile.slots,"reel");
        if (profile.holder) fact(tr("Halterung","Holder"), profile.holder === "internal" ?
          tr("Intern","Internal") : tr("Extern","External"),"reel");
        if (profile.technology !== "resin" && !profile.conflict) {
          const units = profile.units || {};
          if (!Object.keys(units).length && (profile.ace !== undefined || profile.functions?.includes("multi_color_box")))
            accessory("ACE","ace",profile.ace);
          for (const index of ["0","1"]) {
            const type = units[index];
            if (type) fact("ACE " + (Number(index)+1), type === "ace_2_pro" ? "ACE 2 Pro" :
              type === "ace_1_pro" ? "ACE 1 Pro" : tr("Erkannt","Detected"),"ace","yes");
          }
        }
        accessory(tr("Kamera","Camera"),"camera",profile.camera);
        accessory(tr("USB-Speicher","USB storage"),"usb",profile.usb);
      }
      const features = {
        axle_movement:tr("Achsenbewegung","Axis motion"), file_manager:tr("Dateiverwaltung","File management"),
        exposure_test:tr("Belichtungstest","Exposure test"), lcd_peer_video:tr("LCD-Kamera","LCD camera"),
        fdm_axis_move:tr("FDM-Achsenbewegung","FDM axis motion"), fdm_peer_video:tr("FDM-Kamera","FDM camera"),
        device_startup_self_test:tr("Geräteselbsttest","Device self-test"),
        print_startup_self_test:tr("Selbsttest vor Druck","Pre-print self-test"),
        automatic_operation:tr("Automatikbetrieb","Automatic operation"),
        residue_clean:tr("Rückstandsreinigung","Residue cleaning"), novice_guide:tr("Einrichtungsassistent","Setup guide"),
        release_film:tr("Trennfolie","Release film"), task_mode:tr("Auftragsmodus","Task mode"),
        lcd_intelligent_materials_box:tr("Intelligenter Resinbehälter","Smart resin container"),
        lcd_auto_out_in_materials:tr("Automatische Resinzufuhr und Entnahme","Automatic resin feed and removal"),
        m7pro_automatic_operation:tr("M7 Pro Automatik","M7 Pro automation"),
        ai_detection:tr("KI-Erkennung","AI detection"), auto_leveler:tr("Automatische Nivellierung","Auto leveling"),
        vibration_compensation:tr("Vibrationskompensation","Vibration compensation"),
        time_lapse:tr("Zeitraffer","Time lapse"), video_light:tr("Kameralicht","Camera light"),
        box_light:tr("Gehäusebeleuchtung","Chamber light"), multi_color_box:tr("Mehrfarbdruck","Multicolor printing")
      };
      add(panel,"h4",tr("Vom Drucker gemeldete Funktionen","Printer-reported features"));
      const symbols = {auto_leveler:"level",video_light:"light",box_light:"light",file_manager:"files",
        time_lapse:"clock",lcd_peer_video:"camera",fdm_peer_video:"camera",multi_color_box:"color",
        exposure_test:"light",vibration_compensation:"pulse",lcd_intelligent_materials_box:"vat"};
      const list = add(panel,"ul");
      for (const key of profile.functions || []) {
        if (Object.hasOwn(features,key)) add(list,"li",features[key]).prepend(icon(symbols[key] || "yes"));
      }
      if (!list.childElementCount) add(panel,"div",tr("Keine Angaben","No details reported")).className = "note";
      if (profile.unknown_functions) add(panel,"div",tr("Weitere Kennungen · ","Other codes · ") +
        profile.unknown_functions).className = "note";
    }
    const details = add(info, "details");
    details.className = "connection";
    details.open = expanded;
    disclosure(details, "pulse", tr("Verbindungsdiagnose", "Connection diagnostics"));
    if (["profile","connection","guide","equipment"].includes(focused)) {
      root.querySelector("details." + focused + " summary")?.focus({preventScroll:true});
    }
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
    if (typeof a.session_renewable==="boolean") field(tr("Sitzung erneuern","Session renewal"),
      a.session_renewable?tr("Automatisch","Automatic"):tr("Erneut anmelden","Manual sign-in"));
    if(a.last_session_renewal) field(tr("Zuletzt erneuert","Last renewed"),when(a.last_session_renewal));
    const lamps=Object.entries(a.hardware_control?.items||{}).filter(([k])=>k.endsWith("_light"));
    if(lamps.length) {
      const states={disabled:tr("Deaktiviert","Disabled"),error:tr("Abfrage fehlgeschlagen","Query failed"),
        pending:tr("Ausstehend","Pending"),sent:tr("Gesendet","Sent")};
      if(Object.hasOwn(states,a.light_query)) field(tr("Lichtabfrage","Light query"),states[a.light_query]);
      for(const [k,item] of lamps) if(Object.hasOwn(hardwareNames,k)) {
        const value=item.current??item.last;
        field(tr(...hardwareNames[k]),(typeof value==="boolean"?(value?tr("An","On"):tr("Aus","Off")):
          tr("Keine Antwort","No reply"))+(item.reported_at?" · "+when(item.reported_at):""));
      }
    }
    const checks={matched:["Bestätigt","Confirmed"],verified:["Geprüft","Verified"],no_id:["Kennung fehlt","Missing ID"],
      no_path:["Pfad fehlt","Missing path"],read_only:["Nur Lesen","Read only"],source_mismatch:["Falsches Laufwerk","Wrong drive"],
      path_mismatch:["Abweichender Pfad","Path mismatch"],no_reply:["Keine Antwort","No reply"],
      id_mismatch:["Kennung abweichend","ID mismatch"],ambiguous:["Widersprüchliche Antworten","Conflicting replies"]};
    for(const [drive,state] of Object.entries(a.directory_checks||{}))
      if(Object.hasOwn(checks,state)) field(drive==="usb"?"USB":tr("Intern","Internal"),tr(...checks[state]));
    if (a.next_cloud_poll) field(tr("Cloud frühestens ab", "Cloud check due"), when(a.next_cloud_poll));
    if (a.mqtt_retry_at) field(tr("MQTT-Neuversuch", "MQTT retry"), when(a.mqtt_retry_at));
    if (a.last_error && Object.hasOwn(issues, a.last_error)) {
      const source = a.last_error_source === "mqtt" ? "MQTT" : "Cloud";
      field(tr("Letzter Fehler", "Last error"), source + " · " + issues[a.last_error]);
      field(tr("Fehlerzeitpunkt", "Error time"), when(a.last_error_at));
    }
    if (Number.isInteger(a.http_status)) field("HTTP", a.http_status);
    if (Number.isInteger(a.mqtt_code)) field(tr("MQTT-Code", "MQTT code"), a.mqtt_code);
    if (this.source.user?.is_admin && this.source.callWS) {
      const title=tr("Diagnose herunterladen","Download diagnostics");
      const entity_id=this.config.entity;
      const save=iconButton(details,"save",title,async()=>{
        save.disabled=true;
        try {
          await downloadDiagnostics(this.source,entity_id);
        } catch { save.lastChild.textContent=tr("Export fehlgeschlagen","Export failed"); }
        finally {save.disabled=false;}
      });
      const startLabel=tr("15 Minuten aufzeichnen","Record for 15 minutes");
      const record=iconButton(details,"clock",startLabel,async()=>{
        record.disabled=true;
        try {
          await this.source.callWS({type:"anyprinthub/assistant",action:"record",entity_id});
          record.lastChild.textContent=tr("Aufzeichnung läuft","Recording");
        } catch { record.disabled=false;record.lastChild.textContent=tr("Erneut versuchen","Retry"); }
      });
      record.classList.add("diagDownload");record.append(startLabel);
      save.classList.add("diagDownload");
      save.append(title);
      add(details,"small",tr("Nur dieser Drucker · bis zu 15 Minuten · ohne Namen und Kennungen",
        "This printer only · up to 15 minutes · no names or identifiers"));
    }
  }
}

if (!customElements.get(tag)) {
  customElements.define(tag + "-editor", AnyPrintHubEditor);
  customElements.define(tag, AnyPrintHubCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: tag, name: "AnyPrintHub", description: "Printer, ACE and connection status" });
}

export {add, filamentColor, icon, jobLabels, label, printerArt, sources};
