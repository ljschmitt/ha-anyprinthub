// Home Assistant sidebar. All interactive workflows are owned by the shared card.
const {add, filamentColor, icon, jobLabels, label, printerArt, printerTitle, sources, printRates, printCost,
  cameraAppInfo, downloadDiagnostics} =
  await import("./anyprinthub-card.js" + new URL(import.meta.url).search);
const params=new URL(import.meta.url).searchParams;
const version=params.get("release"), build=params.get("v")?.slice(0,6);

function part(parent,kind,cls,text="") {
  const node=add(parent,kind,text);
  node.className=cls;
  return node;
}
function button(parent,cls,glyph,text,fn) {
  const el=part(parent,"button",cls);
  el.type="button";
  if(glyph) el.append(icon(glyph));
  if(text) add(el,"span",text);
  el.onclick=fn;
  return el;
}
// Read only the metadata needed for preflight, never unpack layer images.
const photonFormats={"Photon Mono M5s":"pm5s","Photon Mono M7 Pro":"pwsz"};
async function photonProfile(file,format){
  const read=async(offset,size)=>{
    if(offset<0 || size<0 || offset+size>file.size || size>8*1024*1024)throw Error();
    return new DataView(await file.slice(offset,offset+size).arrayBuffer());
  };
  const text=(view,i,n)=>new TextDecoder().decode(new Uint8Array(view.buffer,i,n));
  const size=(view,i)=>view.getUint32(i,true);
  const check=(values,layers)=>{
    if(!Number.isInteger(layers)||layers<1 || !values.every(v=>Number.isFinite(v)&&v>=0) ||
       !values[0] || !values[1] || !Number.isInteger(values[4]) || values[4]>layers)throw Error();
    return [...values,layers];
  };
  const head=await read(0,40);
  if(format==="pm5s"){
    if(text(head,0,9)!=="ANYCUBIC\0")throw Error();
    const offset=size(head,20), layersOffset=size(head,36);
    if(offset<40 || layersOffset<offset+40)throw Error();
    const header=await read(offset,40),layers=await read(layersOffset,20);
    if(text(header,0,7)!=="HEADER\0" || text(layers,0,9)!=="LAYERDEF\0" ||
      size(header,12)<24 || layersOffset+16+size(layers,12)>file.size ||
      size(layers,12)<4+size(layers,16))throw Error();
    return check([20,24,28,32,36].map(i=>header.getFloat32(i,true)),size(layers,16));
  }
  if(format!=="pwsz" || size(head,0)!==0x04034b50)throw Error();
  const tail=await read(Math.max(0,file.size-65557),Math.min(65557,file.size));
  let end=tail.byteLength-22;
  while(end>=0 && (size(tail,end)!==0x06054b50 || end+22+tail.getUint16(end+20,true)!==tail.byteLength))end--;
  if(end<0 || size(tail,end+4)!==0)throw Error();
  const offset=size(tail,end+16),length=size(tail,end+12);
  if(offset+length!==file.size-tail.byteLength+end)throw Error();
  const entries=await read(offset,length);
  const layers=new Set();
  let config,controller=false,pos=0;
  for(let i=0;i<tail.getUint16(end+10,true);i++){
    const u16=k=>entries.getUint16(pos+k,true);
    if(size(entries,pos)!==0x02014b50 || u16(8)&1)throw Error();
    const name=text(entries,pos+46,u16(28));
    if(name==="anycubic_photon_resins.pwsp"){
      if(config)throw Error();
      config={compression:u16(10),offset:size(entries,pos+42),bytes:size(entries,pos+20),raw:size(entries,pos+24)};
    }
    if(name==="layers_controller.conf")controller=true;
    const match=/^layer_images\/layer_(\d+)\.(?:pwsz|pw0)Img$/i.exec(name);
    if(match){
      if(!size(entries,pos+20)||layers.has(+match[1]))throw Error();
      layers.add(+match[1]);
    }
    pos+=46+u16(28)+u16(30)+u16(32);
  }
  if(pos!==length||!controller||!layers.size||!config||config.bytes>1048576||config.raw>1048576)throw Error();
  for(let i=0;i<layers.size;i++)if(!layers.has(i))throw Error();
  const local=await read(config.offset,30);
  if(size(local,0)!==0x04034b50 || local.getUint16(8,true)!==config.compression)throw Error();
  const start=config.offset+30+local.getUint16(26,true)+local.getUint16(28,true);
  if(start+config.bytes>offset)throw Error();
  let stream=file.slice(start,start+config.bytes).stream();
  if(config.compression===8)stream=stream.pipeThrough(new DecompressionStream("deflate-raw"));
  else if(config.compression!==0)throw Error();
  const reader=stream.getReader(),bytes=new Uint8Array(config.raw);
  let count=0;
  try{
    while(true){
      const {done,value}=await reader.read();
      if(done)break;
      bytes.set(value,count);count+=value.length;
    }
  }finally{await reader.cancel();}
  if(count!==config.raw)throw Error();
  const {machine_type:printer,machine_extern:settings}=JSON.parse(new TextDecoder().decode(bytes));
  if(!/m7[\s_-]*pro/i.test(printer.name) || settings.active_resins.length!==1)throw Error();
  const resin=[...(settings.user_resins||[]),...(settings.factory_resins||[])].find(r=>r.property?.name===settings.active_resins[0]);
  const s=resin.slicepara;
  return check([s.zthick,s.exposure_time,s.off_time,s.bott_time,s.bott_layers],layers.size);
}

const finite=Number.isFinite;
const online=p=>p.state==="online";
const running=p=>online(p) && !["finished","failed","cancelled"].includes(p.attributes.job_state) &&
  (!!p.attributes.job_state || finite(p.attributes.progress) || p.attributes.work_state==="busy");
const title=p=>printerTitle(p.attributes);
const fmt=(h,n,d=1)=>finite(n)?n.toLocaleString(h.language,{maximumFractionDigits:d}):"—";
function loaded(p) {
  return online(p)?Object.values(p.attributes.filament||{}).flatMap(g=>g.spool_info||[])
    .filter(s=>s.spool_loaded && !s.reserved_by_ace):[];
}
function swatch(parent,slot,tr) {
  const dot=part(parent,"span","dot");
  const c=slot.color;
  if(Array.isArray(c)&&c.length===3&&c.every(n=>Number.isInteger(n)&&n>=0&&n<=255))
    dot.style.backgroundColor="rgb("+c.join(",")+")";
  dot.title=[slot.display_slot,slot.material_type,filamentColor(c,tr)].filter(Boolean).join(" · ");
  dot.setAttribute("aria-label",dot.title);
  return dot;
}

class AnyPrintHubPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode:"open"});
    this.tab="overview";
    this.tr=(de,en)=>label(this.source,de,en);
  }
  set narrow(value) {
    this.compact=value;
    if(this.menu) this.menu.narrow=value;
  }
  set hass(value) {
    this.source=value;
    if(this.menu) this.menu.hass=value;
    if(this.isConnected) this.update();
  }
  connectedCallback() {
    // HA can set properties before the module finishes loading on direct navigation.
    for(const key of ["narrow","hass"]) {
      if(Object.hasOwn(this,key)) {
        const value=this[key];
        delete this[key];
        this[key]=value;
      }
    }
    this.key=null;
    this.update();
  }
  disconnectedCallback() {
    this.shadowRoot.replaceChildren();
    this.cards=[];
    this.menu=null;
    this.key=null;
  }
  go(tab,id=this.selected) {
    this.tab=tab;
    this.selected=id;
    this.key=null;
    this.update();
    this.scroller.scrollTop=0;
    this.heading?.focus({preventScroll:true});
  }
  tabs(p) {
    const t=this.tr;
    const tabs=[["overview","grid",t("Übersicht","Overview")],["printer","printer",t("Drucker","Printer")]];
    if(this.source.user?.is_admin && p) {
      if(p.attributes.device_profile?.technology==="fdm") tabs.push(["reel","reel",t("Spulen","Spools")]);
      if(!p.attributes.device_profile?.observation_only && (p.attributes.device_profile?.technology!=="resin" ||
          photonFormats[p.attributes.device_profile?.model]))
        tabs.push(["files","files",t("Dateien","Files")]);
    }
    tabs.push(["stats","chart",t("Statistik","Statistics")]);
    return tabs;
  }
  update() {
    const h=this.source, t=this.tr;
    if(!h) return;
    const prefs=this.optionsForUser();
    const priority=p=>prefs.order?.indexOf(p.entity_id) ?? -1;
    const list=sources(h).map(p=>{
      const alias=prefs.devices?.[p.entity_id]?.alias;
      if(!alias)return p;
      if(this.named?.get(p)?.alias!==alias){
        this.named??=new WeakMap();
        this.named.set(p,{alias,value:{...p,attributes:{...p.attributes,friendly_name:alias}}});
      }
      return this.named.get(p).value;
    }).sort((a,b)=>(priority(a)<0?Infinity:priority(a))-(priority(b)<0?Infinity:priority(b)) ||
      title(a).localeCompare(title(b),h.language,{numeric:true}));
    let p=list.find(s=>s.entity_id===this.selected);
    if(!p) {
      this.tab="overview";
      p=list.find(s=>s.entity_id===prefs.favorite) || list[0];
      this.selected=p?.entity_id;
    }
    const tabs=this.tabs(p);
    if(!tabs.some(([key])=>key===this.tab)) this.tab="overview";
    const a=p?.attributes;
    // Do not tear down uploads, forms or video on unrelated HA state updates.
    const key=JSON.stringify([h.language,!!h.user?.is_admin,h.user?.id,this.tab,this.selected,a?.device_profile?.technology,!!a?.device_profile?.observation_only,
      this.tab==="printer"?[a?.native_camera?.revision,a?.device_profile?.model,!!a?.device_profile?.conflict]:null]);
    const dark=h.themes?.darkMode;
    if(typeof dark==="boolean") this.dataset.theme=dark?"dark":"light";
    else delete this.dataset.theme;
    if(this.key!==key) {
      this.key=key;
      this.cards=[];
      const root=this.shadowRoot;
      root.replaceChildren();
      add(root,"style",styles);
      const shell=part(root,"div","shell");
      const bar=part(shell,"header","toolbar");
      this.menu=add(bar,"ha-menu-button");
      this.menu.hass=h;
      this.menu.narrow=this.compact;
      const brand=button(bar,"brand","cube","AnyPrintHub",()=>this.go("overview"));
      brand.title=t("Zur Übersicht","Back to overview");
      brand.setAttribute("aria-label","AnyPrintHub · "+brand.title);
      this.bell=button(bar,"alerts","bell","",()=>this.notifications());
      this.bell.setAttribute("aria-haspopup","dialog");
      const settings=button(bar,"settingsButton","cog","",()=>this.settings());
      settings.title=t("Einstellungen","Settings");
      settings.setAttribute("aria-label",settings.title);
      settings.setAttribute("aria-haspopup","dialog");
      if(version && build) {
        const badge=part(bar,"span","version","v"+version+" · "+build);
        badge.title=t("Integrationsversion und Paketkennung","Integration version and package build");
      }
      const nav=add(shell,"nav");
      nav.setAttribute("aria-label","AnyPrintHub");
      for(const [id,glyph,text] of tabs) {
        const b=button(nav,"tab",glyph,text,()=>this.go(id));
        b.dataset.tab=id;
        b.disabled=!p && id!=="overview";
        if(id===this.tab)b.setAttribute("aria-current","page");
      }
      this.scroller=part(shell,"div","scroller");
      const main=add(this.scroller,"main");
      const top=part(main,"div","top");
      this.heading=add(top,"h1",this.tab==="overview"?t("Meine Drucker","My printers"):
        this.tab==="reel"?t("Spulenverwaltung","Spool manager"):
        this.tab==="files"?(a?.device_profile?.technology==="resin"?t("Harzdruck vorbereiten","Prepare resin print"):t("Dateimanager","File manager")):
        this.tab==="printer"?t("Druckeransicht","Printer view"):t("Statistik","Statistics"));
      this.heading.tabIndex=-1;
      this.selection=part(top,"div","selection");
      this.content=part(main,"div","content "+this.tab);
      this.previous=null;
      this.options=null;
      if(p && this.tab!=="overview") this.page(p);
    }
    this.feed=list.flatMap(device=>(device.attributes.notifications||[]).map(row=>({...row,device})))
      .sort((a,b)=>b.at.localeCompare(a.at)||b.sequence-a.sequence);
    const latest=this.feed[0];
    const stamp=latest && latest.device.entity_id+latest.at+latest.sequence;
    const unread=latest && stamp!==this.seen;
    this.bell.classList.toggle("unread",!!unread);
    this.bell.title=t("Meldungen","Notifications")+(unread?t(" · Neu"," · New"):"");
    this.bell.setAttribute("aria-label",this.bell.title);
    this.stamp=stamp;
    if(this.tab==="overview") {
      if(!this.previous || list.length!==this.previous.length || list.some((s,i)=>s!==this.previous[i]))
        this.overview(list);
    } else {
      const signature=JSON.stringify(list.map(s=>[s.entity_id,title(s),s.state]));
      if(this.options!==signature) {
        this.options=signature;
        this.selection.replaceChildren();
        this.selection.append(icon("cube"));
        const select=add(this.selection,"select");
        select.setAttribute("aria-label",t("Drucker auswählen","Select printer"));
        const names=list.map(title);
        for(const [i,s] of list.entries()) {
          const n=names[i];
          const suffix=names.filter(x=>x===n).length>1 ? " · "+(i+1) : "";
          select.add(new Option(n+suffix+(online(s)?"":" · Offline"),s.entity_id));
        }
        select.value=this.selected;
        select.onchange=()=>this.go(this.tab,select.value);
      }
      for(const card of this.cards) card.hass=h;
      if(this.aside && (!this.previous || !this.previous.includes(p))) this.context(p);
      if(this.tab==="stats" && this.previous && this.oldCount!==a.print_count) this.statistics(p);
      this.oldCount=a.print_count;
    }
    this.previous=list;
    this.shadowRoot.querySelector("dialog.preferences")?.refresh?.();
  }
  overview(list) {
    const h=this.source,t=this.tr, states=jobLabels(t);
    const last=this.shadowRoot.activeElement?.dataset.focus;
    const main=this.content;
    main.replaceChildren();
    this.selection.replaceChildren();
    if(!list.length) {
      const empty=part(main,"section","paper empty");
      empty.append(icon("printer"));
      add(empty,"h2",t("Keine Drucker verfügbar","No printers available"));
      add(empty,"p",t("Prüfe die Druckerauswahl und deine Leserechte.","Check printer selection and your read permissions."));
      return;
    }
    const connected=list.filter(online).length;
    part(this.selection,"span",connected?"summary":"summary none",connected+" / "+list.length+" online");
    const active=list.filter(running).length;
    if(active) part(this.selection,"span","summary active",active+t(" im Druck"," printing"));
    for(const p of list) {
      const a=p.attributes,d=a.device_profile||{},on=online(p),busy=running(p);
      const tile=part(main,"article","paper tile"+(on?"":" offline"));
      const open=button(tile,"open",null,"",()=>this.go("printer",p.entity_id));
      open.dataset.focus="printer"+p.entity_id;
      const frame=part(open,"span","frame");
      frame.append(printerArt(d));
      const units=Object.keys(d.units||{}).length;
      if(d.technology==="resin") part(frame,"small","aceTag",t("Harz · LCD","Resin · LCD"));
      else if(on && units) part(frame,"small","aceTag",units>1?units+" × ACE":"ACE");
      const info=part(open,"span","info");
      const name=part(info,"b","name",title(p));
      name.append(icon("chevron"));
      if(d.model && !title(p).toLowerCase().includes(d.model.toLowerCase())) part(info,"span","model",d.model);
      const state=on ? (busy ? (states[a.job_phase]||states[a.job_state]||t("Beschäftigt","Busy")) :
        a.work_state==="free"?t("Leerlauf","Idle"):"Online") : p.state==="offline"?"Offline":t("Nicht verfügbar","Unavailable");
      part(info,"span","badge"+(busy?" busy":"")+(a.job_state==="paused"?" paused":""),state);
      if(on) {
        const temperatures=part(info,"span","temperatures");
        if(d.technology==="resin") {
          if(busy && finite(a.job_current_layer)) add(temperatures,"span",t("Schicht ","Layer ")+a.job_current_layer+
            (finite(a.job_total_layers)?" / "+a.job_total_layers:"")).prepend(icon("cube"));
          if(busy && finite(a.resin_ml)) add(temperatures,"span",fmt(h,a.resin_ml)+" ml").prepend(icon("vat"));
          if(busy && finite(a.job_on_time) && !finite(a.resin_ml)) add(temperatures,"span",fmt(h,a.job_on_time,3)+" s").prepend(icon("clock"));
        } else for(const [field,glyph,desc] of [["nozzle_temperature","nozzle",t("Düse","Nozzle")],
          ["bed_temperature","bed",t("Druckbett","Bed")]]) {
          const display=this.optionsForUser().devices[p.entity_id];
          if(!finite(a[field]) || display?.hidden?.includes(field)) continue;
          const val=add(temperatures,"span",display?.temp==="F"?fmt(h,a[field]*1.8+32)+" °F":fmt(h,a[field])+" °C");
          val.prepend(icon(glyph));val.title=desc;val.setAttribute("aria-label",desc+" "+val.textContent);
        }
        if(!temperatures.childElementCount && finite(a.print_count))
          add(temperatures,"span",a.print_count+t(" Drucke"," prints")).prepend(icon("cube"));
      }
      const line=part(open,"span","line");
      if(busy) {
        const pct=finite(a.progress)?Math.max(0,Math.min(100,a.progress)):null;
        const row=part(line,"span","between");
        part(row,"b","job",a.job_name||t("Druckauftrag","Print job")).dir="auto";
        if(pct!==null) add(row,"b",fmt(h,pct)+" %");
        const progress=add(line,"progress");
        progress.max=100;
        progress.setAttribute("aria-label",t("Druckfortschritt","Print progress"));
        if(pct!==null) progress.value=pct;
        if(finite(a.job_time_remaining)) {
          const n=Math.max(0,Math.round(a.job_time_remaining));
          add(line,"small",t("Noch ","Remaining ")+(n>=60?Math.floor(n/60)+" h ":"")+n%60+" min");
        }
      } else if(on) {
        const row=part(line,"span","between");
        const seen=d.technology==="resin"?[]:loaded(p);
        if(seen.length) {
          const colors=part(row,"span","colors");
          for(const s of seen.slice(0,8)) swatch(colors,s,t);
          if(seen.length>8) add(colors,"small","+"+(seen.length-8));
        }
        if(finite(a.print_count)) add(row,"span",a.print_count+t(" Drucke"," prints"));
        if(finite(a.total_print_time) && a.total_print_time_unit==="s")
          add(row,"span",fmt(h,a.total_print_time/3600)+" h").prepend(icon("clock"));
      } else add(line,"small",t("Keine Live-Daten","No live data"));
      const foot=part(tile,"footer","quick");
      for(const [id,glyph,text] of this.tabs(p).slice(2)) {
        const b=button(foot,"",glyph,text,()=>this.go(id,p.entity_id));
        b.dataset.focus=id+p.entity_id;
        b.title=title(p)+" · "+text;
      }
    }
    if(last) Array.from(main.querySelectorAll("button")).find(el=>el.dataset.focus===last)?.focus({preventScroll:true});
  }
  card(node,p,view) {
    const card=add(node,"anyprinthub-card");
    card.setConfig({entity:p.entity_id,display:this.optionsForUser().devices?.[p.entity_id]});
    if(!view) card.setAttribute("data-detail","");
    card.hass=this.source;
    if(view) card.mountWorkspace(view);
    this.cards.push(card);
    return card;
  }
  optionsForUser(data) {
    const key="anyprinthub.preferences."+this.source.user?.id;
    try{
      if(data)localStorage.setItem(key,JSON.stringify(data));
      const saved=JSON.parse(localStorage.getItem(key));
      return saved && typeof saved==="object" && !Array.isArray(saved) && Array.isArray(saved.order) &&
        saved.devices && typeof saved.devices==="object" ? saved : {order:[],devices:{}};
    }catch{return data?null:{order:[],devices:{}};}
  }
  layout(entity,save) {
    const key="anyprinthub.layout."+this.source.user?.id+"."+entity;
    try {
      if(save) localStorage.setItem(key,JSON.stringify(save));
      const data=JSON.parse(localStorage.getItem(key));
      return Array.isArray(data)?data.filter(v=>["preview","shortcuts","hardware","spools","info"].includes(v)):[];
    }catch{return save?null:[];}
  }
  applyLayout(entity) {
    if(this.tab!=="printer" || entity!==this.selected) return;
    const card=this.content.querySelector("anyprinthub-card[data-detail]");
    if(card){
      card.setAttribute("data-hide",this.layout(entity).join(" "));
      const display=this.optionsForUser().devices?.[entity]||{};
      card.dataset.arrangement=display.arrangement||"auto";
      card.dataset.density=display.density||"normal";
    }
  }
  page(p) {
    const main=this.content,a=p.attributes,t=this.tr;
    this.aside=null;
    if(this.tab==="printer") {
      const detail=this.card(part(main,"section","detail"),p);
      // Keep video and the animated canvas mounted across status updates.
      this.applyLayout(p.entity_id);
      const col=part(detail,"div","column");
      col.slot="preview";
      if(this.source.user?.is_admin && online(p) && a.native_camera?.revision) {
        this.card(part(col,"section","paper"),p,"native");
      } else {
        this.aside=part(col,"aside","paper fallback");
      }
      const shortcuts=part(col,"div","quick paper");
      for(const [id,glyph,text] of this.tabs(p).slice(2))
        button(shortcuts,"",glyph,text,()=>this.go(id));
    } else if(this.tab==="stats") {
      this.charts=part(main,"section","column");
      this.statistics(p);
      this.card(part(main,"section","paper records"),p,"history");
    } else {
      this.aside=part(main,"aside","paper");
      if(this.tab==="files" && a.device_profile?.technology==="resin")this.photon(part(main,"section","paper photon"),p);
      else this.card(part(main,"section","paper workspace"),p,this.tab);
    }
  }
  photon(root,p){
    const t=this.tr,model=p.attributes.device_profile.model,format=photonFormats[model];
    add(root,"h2","Photon Workshop");
    add(root,"p",model+" · ."+format);
    add(root,"small",t("Prüfung im Browser. Die Datei bleibt auf deinem Gerät.","Checked in this browser. The file stays on this device."));
    const input=add(root,"input");input.type="file";input.hidden=true;input.accept="."+format;
    const pick=button(root,"prefAction","files",t("Druckdatei auswählen","Select print file"),()=>input.click());
    const out=add(root,"section");out.role="status";
    input.onchange=async()=>{
      const file=input.files[0];if(!file)return;
      input.value="";pick.disabled=true;out.replaceChildren();
      try{
        if(!file.name.toLowerCase().endsWith("."+format)){
          add(out,"p",t("Falsches Dateiformat für diesen Drucker. Erwartet wird ","Wrong file format. Expected " )+"."+format);return;
        }
        const values=await photonProfile(file,format);
        if(!root.isConnected)return;
        add(out,"h3",file.name);
        const grid=part(out,"div","healthGrid");
        [[t("Schichtdicke","Layer height")," mm"],[t("Belichtung","Exposure")," s"],[t("Pause","Light-off")," s"],
         [t("Bodenbelichtung","Bottom exposure")," s"],[t("Bodenschichten","Bottom layers"),""],[t("Schichten","Layers"),""]]
        .forEach(([name,unit],i)=>{
          const cell=add(grid,"div");add(cell,"small",name);add(cell,"b",fmt(this.source,values[i],4)+unit);
        });
        add(out,"p",t("Profil gelesen. Prüfe Modell, Harz und Belichtung in Photon Workshop. Schichtbilder und abweichende Einzelschichten wurden nicht geprüft.",
          "Profile read. Verify model, resin and exposure in Photon Workshop. Layer images and individual layer overrides were not checked."));
      }catch{add(out,"p",t("Profil nicht eindeutig lesbar. Prüfe das Druckermodell und exportiere die Datei erneut in Photon Workshop.",
        "Unable to identify a single profile. Check the printer model and export again in Photon Workshop."));}
      finally{pick.disabled=false;}
    };
    add(root,"small",t("Zum Drucken die geprüfte Datei in Photon Workshop oder am Drucker öffnen.","Open the file in Photon Workshop or on the printer to start printing."));
  }
  context(p) {
    const t=this.tr,h=this.source,a=p.attributes,root=this.aside;
    root.replaceChildren();
    const frame=part(root,"div","frame");
    const id=a.job_image_entity;
    const url=h.states[id]?.attributes?.entity_picture;
    if(this.tab==="printer" && running(p) && /^image\.[a-z0-9_]+$/.test(id) &&
        url?.startsWith("/api/image_proxy/"+id+"?")) {
      const img=add(frame,"img");
      img.alt=t("Druckvorschau","Print preview");
      img.onerror=()=>frame.replaceChildren(printerArt(a.device_profile));
      img.src=url;
    } else frame.append(printerArt(a.device_profile));
    const text=part(root,"div","side");
    add(text,"h2",title(p));
    if(this.tab==="printer") {
      add(text,"p",online(p)?t("Modell- und Druckvorschau","Model and print preview"):t("Drucker offline","Printer offline"));
      return;
    }
    if(a.device_profile?.technology==="resin"){
      add(text,"p","Photon Workshop · Resin / LCD");
      return;
    }
    const rows=loaded(p);
    if(!rows.length) {
      add(text,"p",online(p)?t("Keine geladenen Spulen gemeldet.","No loaded spools reported."):t("Drucker offline","Printer offline"));
      return;
    }
    for(const slot of rows) {
      const row=part(text,"div","slot");
      swatch(row,slot,t);
      add(row,"b",(slot.display_slot??"–")+" · "+(slot.material_type||"—"));
      const mass=part(row,"span",slot.low?"low":"",finite(slot.remaining_g)?
        (slot.estimated?"≈ ":"")+fmt(h,slot.remaining_g)+" g":"—");
      mass.title=slot.low?t("Wenig Material","Running low"):t("Restmenge","Remaining");
    }
  }
  settings() {
    const t=this.tr, admin=this.source.user?.is_admin;
    const dialog=part(this.shadowRoot,"dialog","inbox preferences");
    const heading=part(dialog,"div","prefHead");
    const back=button(heading,"refresh","back","",()=>show());
    back.setAttribute("aria-label",t("Zurück","Back"));
    const name=add(heading,"h2");
    name.id="settings-title";
    dialog.setAttribute("aria-labelledby",name.id);
    button(heading,"refresh","close","",()=>dialog.close()).setAttribute("aria-label",t("Schließen","Close"));
    const body=part(dialog,"div","prefBody");
    const sections=[
      ["printers","printer",t("Drucker","Printers"),t("Drucker auswählen und verwalten","Select and manage printers")],
      ["layout","grid",t("Darstellung","Appearance"),t("Druckeransicht anpassen","Customize printer view")],
      ["links","light",t("HA-Geräte","HA devices"),t("Steckdose, Licht und Kamera verknüpfen","Link power, lighting and camera")],
      ["camera","camera",t("Kamera","Camera"),t("App-Status, Version und Updates","App status, version and updates")],
      ["filament","reel",t("Filament","Filament"),t("Verbrauch und Einstellungen je Rolle","Usage and individual spool settings")],
      ["cost","euro",t("Kosten","Costs"),t("Material, Leistung und Strompreis","Material, power and electricity rates")],
      ["diagnostics","pulse",t("Diagnose","Diagnostics"),admin?t("Verbindung und Diagnoseexport","Connection and diagnostic export"):t("Verbindungsstatus","Connection status")],
      ["about","info",t("Über AnyPrintHub","About AnyPrintHub"),t("Version und Änderungen","Version and changes")],
      ["migration","history",t("Migration","Migration"),t("V1-Zuordnung und Automationen prüfen","Review V1 mapping and automations")],
      ["check","yes",t("Installationscheck","Installation check"),t("Datenbank, Sicherung und Beta-Bereitschaft","Database, backup and beta readiness")]
    ];
    let selected=this.selected, section, signature, inventoryChanged=false;
    const identity=()=>JSON.stringify(this.previous.map(p=>[p.entity_id,title(p),p.attributes.device_profile?.technology,
      this.source.entities?.[p.entity_id]?.device_id]));
    const show=(key)=>{
      const previous=section;
      section=key;
      signature=identity();
      const list=key==="filament"?this.previous.filter(p=>p.attributes.device_profile?.technology==="fdm"):this.previous;
      const current=list.find(p=>p.entity_id===selected) || list[0];
      selected=current?.entity_id;
      const device=this.source.entities?.[selected]?.device_id;
      body.replaceChildren();
      body.scrollTop=0;
      back.hidden=!key;
      name.textContent=key?sections.find(row=>row[0]===key)[2]:t("Einstellungen","Settings");
      const page=part(body,"div","prefPage");
      const link=(text,url,glyph="arrow")=>{
        const a=part(page,"a","prefAction",text);
        a.href=url;
        a.append(icon(glyph));
        return a;
      };
      const field=(key,value)=>{
        const row=part(page,"div","prefField");
        add(row,"span",key);
        return add(row,"b",value);
      };
      const row=(id,glyph,text,hint,click)=>{
        const btn=button(page,"prefRow",glyph,"",click);
        btn.dataset.section=id;
        const copy=add(btn,"span");
        add(copy,"b",text);
        add(copy,"small",hint);
        btn.append(icon("arrow"));
        return btn;
      };
      const open=()=>{dialog.close();this.go("printer",selected);};
      const perPrinter=["layout","cost","diagnostics","migration","filament","links","check"].includes(key);
      if(perPrinter && current) {
        const label=part(page,"label","prefPrinter",t("Drucker","Printer"));
        const select=add(label,"select");
        for(const [i,p] of list.entries()) {
          const suffix=list.filter(x=>title(x)===title(p)).length>1 ? " · "+(i+1) : "";
          select.add(new Option(title(p)+suffix,p.entity_id));
        }
        select.value=selected;
        select.onchange=()=>{selected=select.value;show(key);};
      }
      const prefs=this.optionsForUser();
      const entry=prefs.devices[selected]||{};
      const save=()=>{
        prefs.devices[selected]=entry;
        if(!this.optionsForUser(prefs)){
          add(page,"p",t("Speichern im Browser nicht möglich.","Browser storage unavailable.")).role="alert";return;
        }
        dialog.close();
        this.previous=[];
        if(this.tab==="printer" && this.selected===selected){
          const card=this.content.querySelector("anyprinthub-card[data-detail]");
          if(card)card.setConfig({entity:selected,display:entry});
          this.applyLayout(selected);
        }
        this.update();
      };
      const selectOption=(root,text,options,value,change)=>{
        const wrap=part(root,"label","prefPrinter",text), el=add(wrap,"select");
        for(const [id,label] of options)el.add(new Option(label,id));
        el.value=value;
        el.onchange=()=>change(el.value);
        return el;
      };
      const submit=()=>button(page,"prefAction","yes",t("Im Browser speichern","Save in browser"),save);
      if(!key) {
        for(const [id,glyph,text,hint] of sections) {
          if(!admin && ["migration","camera","check"].includes(id)) continue;
          if(id==="filament" && (!admin || current?.attributes.device_profile?.technology!=="fdm")) continue;
          if(id==="migration") part(page,"h3","prefGroup",t("Erweitert","Advanced"));
          row(id,glyph,text,hint,()=>show(id));
        }
      } else if(key==="about") {
        field(t("Version","Version"),version || "—");
        field("Build",build || "—");
        part(page,"h3","prefGroup",t("Neu in diesem Build","New in this build"));
        add(page,"p",t("Verknüpfe HA-Geräte, vergleiche den Materialverbrauch und prüfe V1-Verweise. Firmwareupdates erfordern eine eigene Bestätigung im Druckassistenten.",
          "Link HA devices, compare material usage and check V1 references. Firmware updates require separate confirmation in the print assistant."));
        const log=link(t("Änderungen auf GitHub","Changes on GitHub"),
          "https://github.com/ljschmitt/ha-anyprinthub/commits/feature/anyprinthub-v2-migration/");
        log.target="_blank";log.rel="noopener noreferrer";
      } else if(key==="camera") {
        this.cameraSettings(page,field,link,()=>show(key));
      } else if(!current) {
        add(page,"p",t("Kein Drucker eingerichtet.","No printer configured."));
      } else if(key==="printers") {
        for(const p of list) {
          const active=selected===p.entity_id;
          const btn=row("printer",active?"yes":"printer",title(p),online(p)?"Online":"Offline",
            ()=>{selected=p.entity_id;show(key);});
          btn.setAttribute("aria-pressed",String(active));
          btn.lastChild.remove();
        }
        const original=printerTitle(this.source.states[selected].attributes);
        const label=part(page,"label","prefPrinter",t("Anzeigename","Display name"));
        const alias=add(label,"input");
        alias.maxLength=50;alias.placeholder=original;alias.value=entry.alias||"";
        alias.oninput=()=>entry.alias=alias.value.trim();
        add(page,"small",t("Nur in diesem Browser. Die Namen in HA und auf dem Drucker bleiben erhalten.",
          "Only in this browser. HA and printer names stay unchanged."));
        const pos=list.findIndex(p=>p.entity_id===selected);
        const ids=list.map(p=>p.entity_id);
        selectOption(page,t("Position","Position"),ids.map((_,i)=>[String(i),String(i+1)]),String(pos),index=>{
          const ordered=ids.filter(id=>id!==selected);
          ordered.splice(Number(index),0,selected);
          prefs.order=ordered;
        });
        selectOption(page,t("Standarddrucker","Default printer"),[["",t("Erster der Liste","First in list")],
          ...list.map(p=>[p.entity_id,title(p)])],prefs.favorite||"",id=>prefs.favorite=id);
        const orphan=[...new Set([...Object.keys(prefs.devices),...prefs.order,prefs.favorite])].filter(id=>id&&!ids.includes(id));
        if(orphan.length){
          add(page,"p",orphan.length+t(" gespeicherte Drucker fehlen in der aktuellen Ansicht. Prüfe zuerst deine Geräteauswahl.",
            " saved printers missing from this view. Check selected devices first."));
          button(page,"prefAction","close",t("Lokale Verweise entfernen","Clear local references"),e=>{
            for(const id of orphan)delete prefs.devices[id];
            prefs.order=prefs.order.filter(id=>ids.includes(id));
            if(orphan.includes(prefs.favorite))prefs.favorite="";
            e.currentTarget.disabled=true;
          });
        }
        submit();
        button(page,"prefAction","printer",t("Druckeransicht öffnen","Open printer view"),open);
        if(admin && device) link(t("Gerät in HA verwalten","Manage device in HA"),
          "/config/devices/device/"+encodeURIComponent(device));
        page.update=()=>page.querySelectorAll(".prefRow small").forEach((el,i)=>{
          el.textContent=online(this.source.states[list[i].entity_id])?"Online":"Offline";
        });
      } else if(key==="links"){
        add(page,"p",t("Öffne verknüpfte Geräte in der Druckeransicht über den HA-Gerätedialog. Es wird nichts automatisch geschaltet.",
          "Open linked entities in the printer view using the HA dialog. Nothing switches automatically."));
        for(const [domain,text] of [["switch",t("Steckdose","Power switch")],["light",t("Beleuchtung","Lighting")],["camera",t("Externe Kamera","External camera")]]){
          const choices=Object.values(this.source.states).filter(s=>s.entity_id?.startsWith(domain+".") &&
            !s.attributes?.anyprinthub && (!device || this.source.entities?.[s.entity_id]?.device_id!==device))
            .map(s=>[s.entity_id,(s.attributes.friendly_name||s.entity_id)+" · "+s.entity_id])
            .sort((a,b)=>a[1].localeCompare(b[1]));
          if(entry[domain]&&!choices.some(([id])=>id===entry[domain]))choices.unshift([entry[domain],t("Nicht verfügbar","Unavailable")]);
          selectOption(page,text,[["",t("Keine Verknüpfung","No link")],...choices],entry[domain]||"",value=>entry[domain]=value);
        }
        submit();
      } else if(key==="check" && admin) {
        this.installationCheck(page,current);
      } else if(key==="layout") {
        const hidden=new Set(this.layout(selected));
        const switches=part(page,"div","layoutRows");
        const note=add(page,"p",t("Pro Drucker in diesem Browser gespeichert. Status und Druckfortschritt bleiben sichtbar.",
          "Saved per printer in this browser. Status and print progress stay visible."));
        const persist=()=>{
          if(!this.layout(selected,[...hidden])){
            note.textContent=t("Browserspeicher nicht verfügbar.","Browser storage unavailable.");return;
          }
          this.applyLayout(selected);
        };
        for(const [id,glyph,text] of [["preview","camera",t("Kamera & 3D","Camera & 3D")],
             ["shortcuts","grid",t("Schnellzugriff","Shortcuts")],["hardware","nozzle",t("Hardware & Licht","Hardware & lighting")],
             ["spools","reel",t("Spulen & ACE","Spools & ACE")],["info","info",t("Gerätedetails & Diagnose","Device details & diagnostics")]]){
          if(["spools","hardware"].includes(id) && current.attributes.device_profile?.technology==="resin") continue;
          const el=button(switches,"toggleRow",glyph,text,()=>{
            if(id==="preview" && !hidden.has(id) && this.tab==="printer" && this.selected===selected &&
                this.cards.some(c=>c.shadowRoot.querySelector(".screen video,.screen [data-stream]"))){
              note.textContent=t("Beende zuerst das Livebild.","Stop live video first.");return;
            }
            if(hidden.has(id)) hidden.delete(id);else hidden.add(id);
            el.setAttribute("aria-checked",String(!hidden.has(id)));
            persist();
          });
          el.setAttribute("role","switch");
          el.dataset.part=id;
          el.setAttribute("aria-checked",String(!hidden.has(id)));
          part(el,"i","toggleTrack");
        }
        const extra=part(page,"details","extraLayout");
        add(extra,"summary",t("Anordnung & Messwerte","Arrangement & readings"));
        selectOption(extra,t("Anordnung","Arrangement"),[["auto",t("Automatisch","Auto")],["stack",t("Untereinander","Stacked")],
          ["status",t("Status zuerst","Status first")]],entry.arrangement||"auto",v=>entry.arrangement=v);
        selectOption(extra,t("Messwertgröße","Reading size"),[["normal","Standard"],["large",t("Groß","Large")],["compact",t("Kompakt","Compact")]],
          entry.density||"normal",v=>entry.density=v);
        if(current.attributes.device_profile?.technology!=="resin"){
          selectOption(extra,t("Düse und Druckbett","Nozzle and bed"),[["C","°C"],["F","°F"]],entry.temp||"C",v=>entry.temp=v);
          const round=add(add(extra,"label",t("Temperaturen runden","Round temperatures")),"input");
          round.type="checkbox";round.checked=!!entry.round;
          round.onchange=()=>entry.round=round.checked;
        }
        {
          const scale=part(extra,"label","prefPrinter",t("Zahlengröße","Number scale"));
          const slider=add(scale,"input"), percent=add(scale,"output");
          slider.type="range";slider.min=0;slider.max=3;slider.step=1;
          const levels=[90,100,110,125];
          slider.value=Math.max(0,levels.indexOf(entry.scale||100));
          slider.oninput=()=>{entry.scale=levels[slider.value];percent.textContent=entry.scale+" %";};
          slider.oninput();
          const omit=new Set(entry.hidden||[]);
          add(extra,"small",t("Wähle die sichtbaren Messwerte und ihre Markierungsfarbe.","Pick readings and their accent colors."));
          for(const [key,text] of [["nozzle_temperature",t("Düse","Nozzle")],["bed_temperature",t("Druckbett","Bed")],
               ["nozzle_diameter",t("Durchmesser","Diameter")],["print_count",t("Drucke","Prints")],
               ["total_print_time",t("Druckzeit","Print time")],["total_material_used",t("Material","Material")]]){
            if(current.attributes.device_profile?.technology==="resin" && !["print_count","total_print_time","total_material_used"].includes(key))continue;
            const line=part(extra,"div","readingChoice");
            const row=add(line,"label"), tick=add(row,"input");
            const color=add(line,"input");color.type="color";color.value=entry.colors?.[key]||"#39bfb3";
            color.setAttribute("aria-label",text+" · "+t("Farbe","Color"));
            color.oninput=()=>{entry.colors={...entry.colors,[key]:color.value};};
            tick.type="checkbox";tick.checked=!omit.has(key);add(row,"span",text);
            tick.onchange=()=>{if(tick.checked)omit.delete(key);else omit.add(key);entry.hidden=[...omit];};
          }
        }
        button(extra,"traceButton","refill",t("Farben zurücksetzen","Reset colors"),()=>{
          entry.colors={};extra.querySelectorAll("input[type=color]").forEach(el=>el.value="#39bfb3");
        });
        button(extra,"prefAction","yes",t("Im Browser speichern","Save in browser"),save);
        const sharing=part(page,"details","profileShare");
        add(sharing,"summary",t("Auf anderen Geräten verwenden","Use on other devices"));
        add(sharing,"p",t("Speichere diese Ansicht in deinem HA-Profil. Wähle auf dem anderen Gerät denselben Drucker und lade die Ansicht hier.",
          "Save this view to your HA profile. Select the same printer on the other device and load it here."));
        const result=add(sharing,"small");result.role="status";
        const transfer=async upload=>{
          const profileKey="anyprinthub_layout_"+(device||selected);
          const props=["arrangement","density","temp","round","hidden","scale","colors"];
          const extract=obj=>Object.fromEntries(props.filter(k=>Object.hasOwn(obj,k)).map(k=>[k,obj[k]]));
          const id=selected,user=this.source.user?.id;
          publish.disabled=download.disabled=true;
          try{
            if(upload){
              await this.source.callWS({type:"frontend/set_user_data",key:profileKey,
                value:{parts:[...hidden],view:extract(entry)}});
              result.textContent=t("In deinem HA-Profil gespeichert.","Saved in your HA profile.");
            }else{
              const {value}=await this.source.callWS({type:"frontend/get_user_data",key:profileKey});
              if(!value){result.textContent=t("Für diesen Drucker ist noch keine Ansicht gespeichert.","No view saved for this printer.");return;}
              if(!Array.isArray(value.parts)||!value.view||!Array.isArray(value.view.hidden||[]) ||
                value.parts.some(k=>!["hardware","preview","shortcuts","spools","info"].includes(k)))throw Error();
              if(value.parts.includes("preview") && this.cards.some(c=>c.shadowRoot.querySelector(".screen video,.screen [data-stream]"))){
                result.textContent=t("Beende zuerst das Livebild.","Stop live video first.");return;
              }
              if(id!==selected||!sharing.isConnected||user!==this.source.user?.id)return;
              for(const k of props)delete entry[k];
              Object.assign(entry,extract(value.view));
              if(!this.layout(id,value.parts))throw Error();
            }
            if(id===selected&&sharing.isConnected&&user===this.source.user?.id)save();
          }catch{result.textContent=t("Profil nicht verfügbar. Bitte erneut versuchen.","Profile unavailable. Try again.");}
          finally{publish.disabled=download.disabled=false;}
        };
        const publish=button(sharing,"prefAction","save",t("In HA speichern","Save to HA"),()=>transfer(true));
        const download=button(sharing,"prefAction","refill",t("Ansicht aus HA laden","Load view from HA"),()=>transfer(false));
        button(page,"prefAction","refill",t("Alle Bereiche anzeigen","Show all sections"),()=>{
          hidden.clear();persist();show(key);
        });
      } else if(key==="filament" && admin) {
        const inventory=add(page,"anyprinthub-card");
        inventory.setAttribute("data-settings","");
        inventory.setConfig({entity:selected});
        page.update=()=>{inventory.hass=this.source;};
        page.update();
        inventory.mountWorkspace("reel",()=>{inventoryChanged=true;});
      } else if(key==="cost") {
        const refresh=()=>{
          if(this.tab==="stats" && this.selected===selected) this.statistics(current);
          show(key);
          const note=part(body.firstChild,"p","prefSuccess",t("Kosten aktualisiert","Costs updated"));
          note.role="status";
        };
        this.rateForm(part(page,"div","rates"),current,printRates(this.source,selected),refresh);
      } else if(key==="migration" && admin) {
        if(device) this.migration(part(page,"div","migration"),device);
        else add(page,"p",t("Kein HA-Gerät zugeordnet.","No HA device assigned."));
      } else if(key==="diagnostics") {
        const cloud=field("Cloud",""), mqtt=field("MQTT",""), report=field(t("Letzter MQTT-Bericht","Last MQTT report"),"");
        page.update=()=>{
          const a=this.source.states[selected].attributes;
          const connected=t("Verbunden","Connected");
          cloud.textContent=a.cloud_status==="connected"?connected:t("Nicht verbunden","Disconnected");
          mqtt.textContent=a.mqtt_ready?connected:a.mqtt_status==="disabled"?t("Aus","Off"):t("Nicht bereit","Not ready");
          const date=Date.parse(a.last_mqtt_report);
          report.textContent=Number.isFinite(date)?new Date(date).toLocaleString(this.source.language):"—";
        };
        page.update();
        if(admin) {
          this.healthHistory(page,current.entity_id);
          this.diagnosticHistory(page,current.entity_id);
          const save=button(page,"prefAction","save",t("Diagnose herunterladen","Download diagnostics"),async()=>{
            save.disabled=true;
            try {await downloadDiagnostics(this.source,current.entity_id);}
            catch {note.textContent=t("Export fehlgeschlagen. Versuche es erneut.","Export failed. Try again.");}
            finally {save.disabled=false;}
          });
          const note=add(page,"p",t("Nur dieser Drucker · ohne Namen und Kennungen","This printer only · no names or identifiers"));
          note.role="status";
        }
      }
      if(dialog.open) {
        const focus=key===previous?page.querySelector("[aria-pressed=true],select"):page.querySelector('[data-section="'+previous+'"]');
        (focus || back).focus({preventScroll:true});
      }
    };
    dialog.refresh=()=>{
      if(identity()!==signature) show(section);
      else body.firstChild?.update?.();
    };
    dialog.onkeydown=event=>{
      if(event.key==="Escape" && !event.defaultPrevented) {
        event.preventDefault();
        dialog.close();
      }
    };
    dialog.onclose=()=>{
      dialog.remove();
      if(inventoryChanged && this.isConnected && ["reel","stats"].includes(this.tab)) this.go(this.tab);
    };
    show();
    dialog.showModal();
  }
  async installationCheck(page,printer) {
    const t=this.tr;
    const out=part(page,"section","checks");
    out.role="status";
    const load=async()=>{
      reload.disabled=true;
      out.textContent=t("Prüfe Installation und Sicherungsstand …","Checking installation and backups …");
      const [health,info]=await Promise.allSettled([
        this.source.callWS({type:"anyprinthub/assistant",action:"check_install",entity_id:printer.entity_id}),
        this.source.callWS({type:"backup/info"})
      ]);
      if(!out.isConnected)return;
      out.replaceChildren();
      const data=health.value, list=info.value?.backups||[];
      const times=list.filter(b=>b.homeassistant_included===true).map(b=>Date.parse(b.date))
        .filter(time=>Number.isFinite(time)&&time<=Date.now());
      const last=times.length?Math.max(...times):null;
      const report={version,build,checks:{}};
      const line=(key,text,ok,details)=>{
        const row=part(out,"div","checkLine");
        row.append(icon(ok?"yes":"info"));
        row.classList.toggle("pass",!!ok);
        const value=add(row,"span");
        add(value,"b",text);add(value,"small",details);
        report.checks[key]=!!ok;
      };
      const review=t("Prüfen","Review");
      line("panel",t("Dashboard","Dashboard"),version&&build,[version,build].filter(Boolean).join(" · ")||review);
      line("database",t("Lokaler Verlauf","Local history"),data?.database,data?.database?t("SQLite-Prüfung bestanden","SQLite check passed"):review);
      line("model",t("Modellprofil","Model profile"),data?.known&&!data.limited,printer.attributes.device_profile?.model||review);
      line("cloud","Cloud",data?.cloud==="connected",data?.cloud==="connected"?t("Verbunden","Connected"):review);
      line("mqtt","MQTT",data?.subscribed,data?.subscribed?t("Abonnements bestätigt","Subscriptions confirmed"):t("Aus oder unbestätigt","Off or unconfirmed"));
      line("backup",t("Sicherung mit HA-Konfiguration","HA configuration backup"),
        last && Date.now()-last<7*86400000 && !Object.keys(info.value?.agent_errors||{}).length,
        last?new Date(last).toLocaleString(this.source.language):t("Keine Sicherung nachweisbar","No backup verified"));
      const link=part(out,"a","prefAction",t("Sicherungen öffnen","Open backups"));link.href="/config/backup";
      button(out,"prefAction","save",t("Prüfbericht speichern","Save check report"),()=>this.exportChecks(report,"installation"));
      reload.disabled=false;
    };
    add(page,"p",t("Hinweis bei fehlender oder über sieben Tage alter Sicherung. Kein Wiederherstellungstest. Prüfe vor dem Umstieg auch deine Automationen.",
      "Flags missing backups and backups over seven days old. No restore is performed. Review automations before switching."));
    const reload=button(page,"prefAction","refill",t("Erneut prüfen","Check again"),load);
    await load();
  }
  exportChecks(report,name){
    const link=document.createElement("a");
    link.download="anyprinthub-"+name+".json";
    link.href=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:"application/json"}));
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  }
  healthHistory(page,entity_id){
    const t=this.tr,root=part(page,"details","extraLayout health");
    add(root,"summary",t("Langzeitdiagnose · bis 30 Tage","Long-term health · up to 30 days"));
    const ranges=part(root,"div","mapFilters"),out=add(root,"div");
    out.role="status";
    const draw=async days=>{
      const token=root.token={};
      for(const b of ranges.children)b.setAttribute("aria-pressed",String(b.dataset.days===days));
      out.textContent=t("Lade Verlauf …","Loading history …");
      try{
        const data=(await this.source.callWS({type:"anyprinthub/assistant",action:"health",entity_id}))[days];
        if(root.token!==token || !root.isConnected)return;
        out.replaceChildren();
        const grid=part(out,"div","healthGrid");
        for(const [text,key,unit] of [[t("Beobachtet","Observed"),"seconds"," h"],["Cloud","cloud"," %"],
          ["MQTT","mqtt"," %"],[t("MQTT-Ausfälle","MQTT drops"),"drops",""],
          [t("Neu verbunden","Reconnects"),"reconnects",""],["Ø CPU · HA Core","cpu"," %"],
          [t("RAM-Spitze · HA Core","Peak RAM · HA Core"),"ram"," MiB"]]){
          const cell=add(grid,"div"),v=data[key];
          add(cell,"small",text);
          add(cell,"b",finite(v)?key==="seconds"&&v<3600?Math.floor(v/60)+" min":
            fmt(this.source,key==="seconds"?v/3600:v,2)+unit:"—");
        }
        add(out,"small",t("Verbindung des Kontos während der HA-Laufzeit. MQTT ohne Standby. CPU pro Kern und RAM für ganz HA Core, Stichproben alle 5 Minuten.",
          "Account connectivity while HA runs. MQTT excludes standby. Per-core CPU and memory for all of HA Core, sampled every 5 minutes."));
      }catch{if(root.token===token)out.textContent=t("Noch kein Verlauf verfügbar.","No history available yet.");}
    };
    for(const d of ["1","7","30"])button(ranges,"",null,d==="1"?"24 h":d+t(" Tage"," days"),()=>draw(d)).dataset.days=d;
    root.ontoggle=()=>{if(root.open)draw("1");};
  }
  diagnosticHistory(page,entity_id) {
    const t=this.tr;
    const root=part(page,"section","historyBox");
    const header=part(root,"div","between");
    add(header,"b",t("Verbindungsverlauf","Connection history"));
    const refresh=button(header,"refresh","refill","",()=>load());
    refresh.title=t("Aktualisieren","Refresh");
    refresh.setAttribute("aria-label",refresh.title);
    const content=add(root,"div");
    const names={
      connected:t("Verbunden","Connected"),ready:t("Bereit","Ready"),starting:t("Startet","Starting"),
      idle:t("Wartet","Standby"),disabled:t("Aus","Off"),connecting:t("Verbindet","Connecting"),
      subscribing:t("Abos ausstehend","Awaiting subscriptions"),partial:t("Unvollständig","Partial"),
      disconnected:t("Getrennt","Disconnected"),refused:t("Abgewiesen","Refused"),
      timeout:t("Zeitüberschreitung","Timeout"),rate_limited:t("Wartezeit","Rate limited"),
      printing:t("Druck","Print"),print:t("Druck","Print"),online:t("Online","Online"),
      always:t("Immer","Always"),drying:t("Druck oder Trocknung","Printing or drying"),never:t("Aus","Off")
    };
    const load=async()=>{
      content.replaceChildren();refresh.disabled=true;
      try{
        const result=await this.source.callWS({type:"anyprinthub/assistant",action:"diagnostics",entity_id});
        if(!root.isConnected) return;
        const events=result.events||[], last=events.at(-1), failed=result.queries_failed||[];
        add(content,"small",t("Letzte 15 Minuten","Last 15 minutes")+(result.mode?" · MQTT · "+(names[result.mode]||"—"):""));
        const statuses=[last?.cloud,last?.mqtt];
        const has=(...keys)=>keys.some(k=>statuses.includes(k));
        const hint=has("wrong_account","invalid_auth","credentials_error","refused")?
          t("Prüfe die Kontoanmeldung und melde dich bei Bedarf erneut an.","Check your account and sign in again if required."):
          has("tls_failed","tls_rejected","certificate_error")?
          t("Prüfe die HA-Uhrzeit und das MQTT-Zertifikat in den Integrationsoptionen.","Check the HA clock and MQTT certificate in integration options."):
          has("rate_limited")?t("Die Cloud begrenzt Anfragen. Warte den nächsten automatischen Abruf ab.","Cloud request limit reached. Wait for the next automatic refresh."):
          has("timeout","disconnected","cannot_connect","unavailable")?t("Prüfe die Internetverbindung von HA. Der nächste Abruf erfolgt automatisch.","Check HA internet access. Retries are automatic."):
          has("idle")?t("Der gewählte MQTT-Modus wartet auf Aktivität.","The selected MQTT mode is waiting for activity."):
          has("partial")?t("Einige Druckerdetails fehlen. Prüfe den nächsten Abruf.","Some details are missing. Check the next refresh."):"";
        if(hint) part(content,"p","historyHint",hint);
        if(failed.length) add(content,"p",failed.length+t(" Statusabfragen ohne Bestätigung. Siehe Diagnoseexport."," unconfirmed status queries. See diagnostic export."));
        const timeline=events.filter((e,i)=>!i || e.cloud!==events[i-1].cloud || e.mqtt!==events[i-1].mqtt).reverse();
        if(!timeline.length) add(content,"p",t("Noch keine Änderungen erfasst.","No changes recorded yet."));
        for(const e of timeline){
          const line=part(content,"div","historyLine");
          line.classList.toggle("ok",e.cloud==="connected" && e.mqtt==="ready");
          add(line,"time",new Date(Date.now()-1000*e.age_s).toLocaleTimeString(this.source.language));
          add(line,"span","Cloud · "+(names[e.cloud]||t("Prüfen","Check"))+" / MQTT · "+(names[e.mqtt]||t("Prüfen","Check")));
        }
        const rec=result.recording;
        const trace=part(content,"div","trace");
        add(trace,"b",t("Kurzdiagnose","Short recording"));
        add(trace,"small",rec?t("Aufzeichnung","Recording")+" · "+rec.seconds+" s · "+(rec.active?t("Aktiv","Active"):t("Beendet","Ended")):
          t("15 Minuten · API-Zeiten und MQTT-Typen ohne Inhalte","15 minutes · API timings and MQTT types without payloads"));
        const samples=rec?.samples||[];
        if(samples.length){
          const details=part(trace,"details","extraLayout");
          add(details,"summary",samples.length+t(" Einträge"," events"));
          for(const s of samples.slice(-12).reverse()){
            add(details,"small","+"+s.second+" s · "+(s.source==="mqtt"?"MQTT":"API")+" · "+s.kind+" · "+s.result+
              (Number.isFinite(s.ms)?" · "+s.ms+" ms":""));
          }
        }
        const toggle=button(trace,"traceButton",rec?.active?"close":"pulse",rec?.active?t("Aufnahme beenden","Stop recording"):
          t("15 Minuten aufzeichnen","Record for 15 minutes"),async()=>{
          toggle.disabled=true;
          try{
            await this.source.callWS({type:"anyprinthub/assistant",entity_id,action:rec?.active?"stop_record":"record"});
            await load();
          }catch{toggle.disabled=false;add(trace,"small",t("Aufnahme nicht verfügbar.","Recording unavailable."));}
        });
      }catch{add(content,"p",t("Verlauf nicht verfügbar. Versuche es erneut.","History unavailable. Try again."));}
      finally{refresh.disabled=false;}
    };
    load();
  }
  async cameraSettings(page,field,link,refresh) {
    const t=this.tr;
    const status=field("AnyPrintHub Camera",t("Prüfe …","Checking …"));
    status.role="status";
    try {
      const app=await cameraAppInfo(this.source);
      if(!page.isConnected) return;
      if(app) {
        status.textContent=app.state==="started"?t("Läuft","Running"):app.state==="stopped"?t("Gestoppt","Stopped"):t("Nicht bereit","Not ready");
        field(t("Installiert","Installed"),app.version || "—");
        field(t("Updates","Updates"),app.update_available?t("Verfügbar","Available")+" · "+app.version_latest:
          app.version_latest===app.version?t("Aktuell","Up to date"):t("Unbekannt","Unknown"));
        link(t("App in HA öffnen","Open app in HA"),"/config/app/"+app.slug+"/info");
      } else {
        status.textContent=t("Nicht installiert","Not installed");
        add(page,"p",t("Für lokales HTTP kannst du die App beim ersten Livebild einrichten. Über HTTPS brauchst du sie nicht.",
          "Set up the app when opening live view over local HTTP. HTTPS works without it."));
      }
    } catch {
      if(!page.isConnected) return;
      status.textContent=t("Nicht verfügbar","Unavailable");
      add(page,"p",t("Prüfe, ob Home Assistant Apps unterstützt. Über HTTPS funktioniert die Kamera auch ohne App.",
        "Check whether Home Assistant supports apps. HTTPS live view works without the app."));
    }
    button(page,"prefAction","refill",t("Status prüfen","Check status"),refresh);
  }
  compatibility(row){
    const t=this.tr, old=this.source.states[row.target], current=this.source.states[row.source];
    const warnings=[];
    const key=row.target.split(".").pop();
    if(key.endsWith("_current_status")) warnings.push(t("V1-Status · busy / available / unknown. Für die Verbindung bleibt der separate Online-Status.",
      "V1 status · busy / available / unknown. Connectivity uses the separate online sensor."));
    if(/_file_list_(local|udisk|cloud)$/.test(key))warnings.push(t("V1-Dateiliste · loaded / not loaded. file_info benötigt die Option Dateinamen. Höchstens 100 Einträge je Quelle.",
      "V1 file list · loaded / not loaded. Enable file names for file_info. Up to 100 entries per source."));
    if(key.endsWith("_job_state"))warnings.push(t("Prüfe die Zustandsnamen und die separate Druckphase.","Check state names and the separate job phase."));
    if(row.source!==row.target && old && current){
      const a=old.attributes,b=current.attributes;
      if(a.unit_of_measurement!==b.unit_of_measurement)warnings.push(t("Einheit","Unit")+" · "+(a.unit_of_measurement||"—")+" → "+(b.unit_of_measurement||"—"));
      const missing=Object.keys(a).filter(k=>!Object.hasOwn(b,k)&&!["friendly_name","icon","entity_picture"].includes(k));
      if(missing.length)warnings.push(t("Fehlende Attribute","Missing attributes")+" · "+missing.slice(0,8).join(", "));
      if(a.options && JSON.stringify(a.options)!==JSON.stringify(b.options))warnings.push(t("Zustandswerte weichen ab.","State options differ."));
    }
    return warnings;
  }
  async references(row,host){
    const t=this.tr;
    host.textContent=t("Suche Verweise …","Looking up references …");
    try{
      const refs=new Set();
      for(const id of new Set([row.target,row.source])){
        const found=await this.source.callWS({type:"search/related",item_type:"entity",item_id:id});
        for(const ref of [...(found.automation||[]),...(found.script||[])])refs.add(ref);
      }
      host.replaceChildren();
      for(const id of refs)add(host,"small",this.source.states[id]?.attributes.friendly_name||id);
      if(!refs.size)add(host,"small",t("Keine direkten Verweise gefunden.","No direct references found."));
      add(host,"small",t("Vorlagen und YAML zusätzlich prüfen.","Also check templates and YAML."));
    }catch{host.textContent=t("Verweise in HA manuell prüfen.","Check references manually in HA.");}
  }
  yamlExamples(out,device,rows) {
    const t=this.tr,box=part(out,"details","extraLayout yamlHint");
    add(box,"summary",t("YAML für Automationen","Automation YAML"));
    add(box,"small",t("Beispiele mit deinen aktuellen V2-IDs. Ersetze in HA den passenden Abschnitt und prüfe die Werte. Hier wird nichts ausgeführt.",
      "Examples use your current V2 IDs. Replace the matching section in HA and check the values. Nothing runs here."));
    const choices=[];
    for(const row of rows){
      const id=row.source;
      if(row.target.endsWith("_current_status")){
        for(const state of ["busy","available"])choices.push([t("Status","Status")+" · "+state,
          "condition: state\nentity_id: "+id+"\nstate: '"+state+"'"]);
      } else if(/_file_list_(local|udisk|cloud)$/.test(row.target)){
        const key=row.target.split("_").pop();
        choices.push([t("Dateiliste","File list")+" · "+({local:t("Intern","Internal"),udisk:"USB",cloud:"Cloud"})[key],
          "condition: template\nvalue_template: >-\n  {{ is_state('"+id+"', 'loaded') and\n     state_attr('"+id+"', 'file_info') is not none }}"]);
      }
    }
    const model=this.previous.find(p=>this.source.entities?.[p.entity_id]?.device_id===device)?.attributes.device_profile;
    if(!model?.observation_only && device && /^[a-z0-9_-]+$/i.test(device)){
      const sample=(action,fields)=>choices.push([action,"action: anyprinthub."+action+"\ndata:\n  device_id: '"+device+"'\n  "+fields]);
      if(model?.technology==="fdm"){
        sample("request_file_list_udisk","path: '/'");
        sample("request_file_list_local","path: '/'");
        sample("change_print_fan_speed","speed: <0-100>");
        sample("change_print_target_nozzle_temperature","temperature: <°C>");
        sample("multi_color_box_filament_extrude","box_id: '<0|1>'\n  slot_number: <1-4>\n  finished: false");
      }else if(model?.technology==="resin"){
        sample("change_print_on_time","current: <s>\n  time: <s>\n  confirmed: false");
      }
    }
    if(!choices.length)return box.remove();
    const label=part(box,"label","prefPrinter",t("Bedingung oder Aktion","Condition or action"));
    const select=add(label,"select");
    choices.forEach(([text],i)=>select.add(new Option(text,i)));
    const code=add(box,"textarea");
    code.readOnly=true;
    code.setAttribute("aria-label","YAML");
    const result=add(box,"small");result.role="status";
    select.onchange=()=>{code.value=choices[select.selectedIndex][1];result.textContent="";};
    select.onchange();
    button(box,"prefAction","save",t("YAML kopieren","Copy YAML"),async()=>{
      try{
        if(navigator.clipboard?.writeText)await navigator.clipboard.writeText(code.value);
        else{code.focus();code.select();if(!document.execCommand("copy"))throw Error();}
        result.textContent=t("Kopiert","Copied");
      }catch{code.focus();code.select();result.textContent=t("Markierten Text kopieren.","Copy the selected text.");}
    });
    add(box,"small",t("V1 printer_id → V2 device_id. Platzhalter in < > ersetzen. ACE-Fächer zählen je Box von 1 bis 4.",
      "V1 printer_id → V2 device_id. Replace < > placeholders. ACE slots are numbered 1–4 per box."));
  }
  migration(dialog,device) {
    const t=this.tr;
    add(dialog,"p",t("Wähle den bisherigen Namensanfang des Druckers oder tippe ihn ein. Bei sensor.kobra_x_current_status ist das kobra_x.",
      "Select or type the former printer prefix. For sensor.kobra_x_current_status use kobra_x."));
    const label=add(dialog,"label",t("Bisheriges Präfix","Previous prefix"));
    const input=add(label,"input");
    input.maxLength=64;input.placeholder="kobra_x";input.autocomplete="off";
    const run=button(dialog,"notice","info",t("Zuordnung prüfen","Preview mapping"),async()=>{
      const prefix=input.value.trim().toLowerCase();
      out.replaceChildren();
      if(!/^[a-z0-9]+(?:_[a-z0-9]+)*$/.test(prefix)) {
        out.textContent=t("Verwende kleine Buchstaben, Ziffern und Unterstriche.","Use lowercase letters, digits and underscores.");return;
      }
      run.disabled=input.disabled=true;
      try {
        const result=await this.source.callWS({type:"call_service",domain:"anyprinthub",service:"migrate_entity_ids",
          service_data:{device_id:device,prefix,dry_run:true},return_response:true});
        const rows=result.response.entities;
        const names={available:t("Frei","Available"),occupied:t("Belegt","Occupied"),unchanged:t("Unverändert","Unchanged")};
        add(out,"p",t("Nur V2-Entitäten. Jede Änderung einzeln bestätigen. Prüfe anschließend Automationen und Dashboards.",
          "V2 entities only. Confirm each change separately. Review automations and dashboards afterwards."));
        for(const row of rows)row.warnings=this.compatibility(row);
        const count=rows.filter(r=>r.warnings.length).length;
        add(out,"p",count+t(" Zuordnungen mit Hinweisen. Deaktivierte V1-Entitäten liefern keine Live-Werte zum Vergleich.",
          " mappings with notes. Disabled V1 entities provide no live values for comparison."));
        button(out,"traceButton","save",t("Kurzbericht ohne IDs","Summary without IDs"),()=>this.exportChecks({
          version,build,total:rows.length,review:count,occupied:rows.filter(r=>r.state==="occupied").length,
          available:rows.filter(r=>r.state==="available").length,restorable:rows.filter(r=>r.can_restore).length
        },"migration"));
        this.yamlExamples(out,device,rows);
        const filters=part(out,"div","mapFilters");
        const search=add(out,"input");
        search.type="search";
        search.placeholder=t("Entität suchen","Find entity");
        search.setAttribute("aria-label",search.placeholder);
        const results=add(out,"div");
        let filter="all";
        const matches=(row,key)=>key==="all" || (key==="review"?row.warnings.length:key==="undo"?row.original:row.state===key);
        const change=(row,undo)=>{
          const target=undo?row.original:row.target;
          results.replaceChildren();
          filters.hidden=search.hidden=true;
          const prompt=part(results,"div","mapping");
          add(prompt,"b",undo?t("Frühere ID wiederherstellen?","Restore previous ID?"):t("V2-Entität umbenennen?","Rename V2 entity?"));
          add(prompt,"small",row.source);
          add(prompt,"small","→ "+target);
          add(prompt,"p",t("Verweise in YAML und Automationen können danach ins Leere zeigen. V1 bleibt unverändert.",
            "YAML and automation references may stop working. V1 remains unchanged."));
          const cancel=button(prompt,"prefAction","back",t("Abbrechen","Cancel"),render);
          const apply=button(prompt,"prefAction","yes",t("Änderung bestätigen","Confirm change"),async()=>{
            if(input.value.trim().toLowerCase()!==prefix || !prompt.isConnected) return;
            apply.disabled=cancel.disabled=input.disabled=run.disabled=true;
            try{
              await this.source.callWS({type:"call_service",domain:"anyprinthub",service:"migrate_entity_ids",
                service_data:{device_id:device,prefix,dry_run:false,source:row.source,target,confirmed:true,undo},return_response:true});
              out.textContent=t("Geändert. Für den Rückweg die Zuordnung erneut prüfen und „Rückweg“ wählen.",
                "Changed. Preview the mapping again and choose Restore to revert.");
            }catch{out.textContent=t("Änderung nicht bestätigt. Bitte Zuordnung erneut prüfen.","Change unconfirmed. Preview the mapping again.");}
            finally{input.disabled=run.disabled=false;}
          });
          cancel.focus();
        };
        const render=()=>{
          filters.hidden=search.hidden=false;
          results.replaceChildren();
          for(const btn of filters.children) btn.setAttribute("aria-pressed",String(btn.dataset.filter===filter));
          for(const row of rows){
            if(!matches(row,filter) || ![row.source,row.target,row.original].join(" ").toLowerCase().includes(search.value.trim().toLowerCase())) continue;
            const item=part(results,"div","mapping");
            add(item,"b",names[row.state]);
            add(item,"small",row.source);
            if(row.source!==row.target) add(item,"small","→ "+row.target);
            for(const warning of row.warnings)part(item,"small","compatNote",warning);
            const refs=add(item,"div");
            button(item,"traceButton","info",t("Automationen prüfen","Check automations"),()=>this.references(row,refs));
            if(row.state==="available" && filter!=="undo") button(item,"prefAction","arrow",t("Umbenennen","Rename"),()=>change(row,false));
            if(row.original){
              add(item,"small",t("Vorher ","Previous ")+row.original);
              if(row.can_restore) button(item,"prefAction","back",t("Wiederherstellen","Restore"),()=>change(row,true));
              else add(item,"small",t("Frühere ID bereits belegt.","Previous ID already in use."));
            }
          }
          if(!results.childElementCount) add(results,"p",t("Keine passenden Entitäten.","No matching entities."));
        };
        for(const [key,text] of Object.entries({all:t("Alle","All"),...names,review:t("Hinweise","Notes"),undo:t("Rückweg","Restore")})){
          const count=rows.filter(row=>matches(row,key)).length;
          const btn=button(filters,"",null,text+" · "+count,()=>{filter=key;render();});
          btn.dataset.filter=key;btn.disabled=!count;
        }
        search.oninput=render;render();
      } catch {out.textContent=t("Zuordnung nicht verfügbar. Prüfe deine Adminrechte.","Mapping unavailable. Check your admin access.");}
      finally {run.disabled=input.disabled=false;}
    });
    const out=add(dialog,"div");out.role="status";
    const suggestions=part(dialog,"div","prefixChoices");
    run.before(suggestions);
    const candidates=new Map();
    const update=()=>{
      suggestions.replaceChildren();
      const query=input.value.trim().toLowerCase();
      const names=[...candidates].filter(([prefix,keys])=>keys.size>=2 && prefix.includes(query))
        .map(([prefix])=>prefix).sort();
      if(!names.length) return;
      add(suggestions,"small",t("Aus V1 · Zuordnung bitte prüfen","From V1 · verify the printer"));
      for(const value of names.slice(0,8)){
        const b=button(suggestions,"",input.value===value?"yes":"printer",value,()=>{
          if(input.disabled) return;
          input.value=value;out.replaceChildren();update();run.focus();
        });
        b.setAttribute("aria-pressed",String(input.value===value));
      }
    };
    input.oninput=()=>{out.replaceChildren();update();};
    // Disabled devices can be absent from hass.entities. Read the HA registry
    // only in the administrator's migration dialog. No V1 runtime dependency.
    this.source.callWS({type:"config/entity_registry/list"}).then(rows=>{
      if(!dialog.isConnected) return;
      for(const row of rows){
        if(row.platform!=="anycubic_ha_integration") continue;
        const match=/^[a-z_]+\.([a-z0-9]+(?:_[a-z0-9]+)*)_(current_status|printer_online|print_count|total_print_time|nozzle_temperature|job_progress|mqtt_connection_active|ace_spools)$/.exec(row.entity_id);
        if(!match || match[1].length>64) continue;
        if(!candidates.has(match[1])) candidates.set(match[1],new Set());
        candidates.get(match[1]).add(match[2]);
      }
      update();
    }).catch(()=>{});
  }
  notifications() {
    const t=this.tr;
    this.seen=this.stamp;
    this.bell.classList.remove("unread");
    this.bell.title=t("Meldungen","Notifications");
    this.bell.setAttribute("aria-label",this.bell.title);
    const dialog=part(this.shadowRoot,"dialog","inbox");
    dialog.setAttribute("aria-label",this.bell.title);
    const heading=part(dialog,"div","between");
    add(heading,"h2",this.bell.title);
    button(heading,"refresh","close","",()=>dialog.close()).setAttribute("aria-label",t("Schließen","Close"));
    add(dialog,"small",t("Die letzten 20 Meldungen je Drucker seit dem Laden der Integration.",
      "Last 20 notifications per printer since the integration loaded."));
    const labels={started:t("Druck gestartet","Print started"),paused:t("Druck pausiert","Print paused"),
      resumed:t("Druck fortgesetzt","Print resumed"),finished:t("Druck fertig","Print completed"),
      cancelled:t("Druck abgebrochen","Print cancelled"),failed:t("Druck fehlgeschlagen","Print failed"),
      print_cloud_start:t("Startauftrag an Cloud übermittelt","Start submitted to cloud"),
      mqtt_lost:t("MQTT unterbrochen","MQTT interrupted"),mqtt_restored:t("MQTT wieder verbunden","MQTT reconnected"),
      material_shortage:t("Material reicht nicht aus","Insufficient material"),
      filament_missing:t("Kein Filament im Extruder erkannt","No filament detected in extruder"),
      drying_ended:t("Trocknung beendet","Drying ended"),printer_error:t("Druckermeldung","Printer alert")};
    const date=new Intl.DateTimeFormat(this.source.language,{dateStyle:"short",timeStyle:"short",timeZone:this.source.config?.time_zone});
    if(!this.feed.length) add(dialog,"p",t("Noch keine Meldungen.","No notifications yet."));
    for(const row of this.feed) {
      const bad=["failed","printer_error","filament_missing","material_shortage","mqtt_lost"].includes(row.type);
      const line=button(dialog,"notice"+(bad?" problem":""),bad?"info":row.type==="finished"?"yes":"printer","",()=>{
        dialog.close();this.go("printer",row.device.entity_id);
      });
      const text=add(line,"span");
      add(text,"b",(labels[row.type]||row.type)+(row.box?" · ACE "+row.box:"")+(row.code?" · "+row.code:""));
      add(text,"small",title(row.device)+" · "+date.format(new Date(row.at)));
      line.append(icon("chevron"));
    }
    dialog.onclose=()=>dialog.remove();
    dialog.showModal();
  }
  costs(charts,p,totals,rates) {
    const t=this.tr, h=this.source;
    const box=part(charts,"div","paper block");
    const heading=part(box,"div","between");
    add(heading,"h2",t("Druckkosten","Print costs")).prepend(icon("euro"));
    const resin=p.attributes.device_profile?.technology==="resin";
    const base=resin?totals.resin_basis:totals.cost_basis;
    const cost=base && printCost(rates,resin?base.ml:base.grams,base.minutes);
    const money=v=>v.toLocaleString(h.language,{style:"currency",currency:"EUR"});
    if(cost) {
      add(heading,"strong","≈ "+money(cost.total));
      for(const [name,value] of [[t("Material","Material"),cost.material],
          [t("Strom","Power")+" · "+fmt(h,cost.kwh,2)+" kWh",cost.energy]]) {
        const line=part(box,"div","bill");
        add(line,"span",name);add(line,"b",money(value));
      }
      add(box,"small",base.count+t(" von "," of ")+totals.count+t(" Drucken mit Menge und Druckzeit."," prints with quantity and duration."));
    } else add(box,"p",rates?t("Noch kein Druck mit Menge und Druckzeit.","No print with both quantity and duration yet."):
      t("Hinterlege deine Preise für eine Schätzung pro Druck und Monat.","Set your rates to estimate costs per print and month."));
    const settings=add(box,"details");
    settings.className="rates";
    add(settings,"summary",rates?t("Preise anpassen","Edit rates"):t("Preise einrichten","Set rates"));
    this.rateForm(settings,p,rates,()=>this.go("stats",p.entity_id));
  }
  rateForm(settings,p,rates,onSaved) {
    const t=this.tr,h=this.source;
    const resin=p.attributes.device_profile?.technology==="resin";
    const form=add(settings,"form");
    const fields=[resin?t("Harz (€/l)","Resin (€/l)"):t("Filament (€/kg)","Filament (€/kg)"),t("Ø Leistung (W)","Avg. power (W)"),t("Strom (€/kWh)","Electricity (€/kWh)")].map((name,i)=>{
      const label=add(form,"label",name);
      const input=add(label,"input");
      input.type="number";input.inputMode="decimal";input.min="0";input.max=String([10000,5000,100][i]);input.step="any";
      input.required=true;input.value=rates?.[i]??"";
      return input;
    });
    add(form,"small",t("Nur in diesem Browser für diesen Drucker. Alle Schätzungen nutzen die aktuellen Preise und die mittlere Leistung. Spulenbuchungen bleiben getrennt.",
      "Only in this browser for this printer. All estimates use current rates and average power. Spool records stay separate."));
    const actions=part(form,"div","between");
    const error=add(form,"small");error.role="alert";
    const save=values=>{
      if(printRates(h,p.entity_id,values)) onSaved();
      else error.textContent=t("Browserspeicher nicht verfügbar.","Browser storage unavailable.");
    };
    const submit=add(actions,"button",t("Speichern","Save"));submit.type="submit";
    if(rates) button(actions,"",null,t("Zurücksetzen","Reset"),()=>save(null));
    form.onsubmit=e=>{e.preventDefault();save(fields.map(input=>input.valueAsNumber));};
  }
  async statistics(p) {
    const t=this.tr,h=this.source;
    const charts=this.charts;
    const generation=this.sequence=Symbol();
    const n=(v,d)=>fmt(h,v,d);
    charts.replaceChildren();
    part(charts,"div","paper block",t("Statistik wird geladen …","Loading statistics …")).role="status";
    try {
      const data=await h.callWS({type:"anyprinthub/history",entity_id:p.entity_id,statistics:true});
      if(!charts.isConnected || this.sequence!==generation) return;
      charts.replaceChildren();
      const {results,totals,months,account}=data;
      const resin=p.attributes.device_profile?.technology==="resin";
      const basis=resin?"resin_basis":"cost_basis";
      const panel=part(charts,"div","paper block");
      const heading=part(panel,"div","between");
      add(heading,"h2",t("Druckbilanz","Print results"));
      const refresh=button(heading,"refresh","refill","",()=>this.statistics(p));
      refresh.title=t("Aktualisieren","Refresh");
      refresh.setAttribute("aria-label",refresh.title);
      const full=totals.count;
      if(full) {
        const outcome=part(panel,"div","outcome");
        const ring=part(outcome,"div","ring");
        const completed=100*results.finished/full, stopped=completed+100*results.cancelled/full;
        ring.style.background="conic-gradient(var(--jade) "+completed+"%, var(--amber) 0 "+stopped+"%, var(--red) 0)";
        const core=part(ring,"div","core");
        add(core,"strong",n(completed,0)+" %");
        add(core,"small",t("Erfolg","Success"));
        const legend=part(outcome,"div","legend");
        for(const [id,color] of [["finished","jade"],["cancelled","amber"],["failed","red"]]) {
          const line=part(legend,"div","legendRow");
          part(line,"i","").style.background="var(--"+color+")";
          add(line,"span",jobLabels(t)[id]);
          add(line,"b",n(results[id]));
        }
        const metrics=part(panel,"div","metrics");
        const metric=(label,value,info)=>{
          const field=add(metrics,"div");
          add(field,"small",label);
          add(field,"strong",value);
          if(info) add(field,"small",info);
        };
        metric(t("Drucke","Prints"),n(full),t("Lokal","Local"));
        const share=count=>count<full ? count+t(" von "," of ")+full:"";
        metric(t("Druckzeit","Print time"),totals.timed?n(totals.minutes/60)+" h":"—",share(totals.timed));
        if(resin) metric(t("Harz","Resin"),totals.measured?n(totals.ml)+" ml":"—",share(totals.measured||0));
        else metric(t("Material","Material"),totals.weighed?(totals.estimated?"≈ ":"")+n(totals.grams)+" g":"—",share(totals.weighed));
        if(!resin && totals.estimated) add(panel,"p",t("≈ enthält Slicer-Schätzungen.","≈ includes slicer estimates."));
      } else add(panel,"p",t("Es gibt noch keine abgeschlossenen Aufträge im lokalen Verlauf.","No completed jobs in local history yet."));
      const rates=printRates(h,p.entity_id);
      if(resin || p.attributes.device_profile?.technology==="fdm") this.costs(charts,p,totals,rates);
      if(months.length) {
        const trend=part(charts,"div","paper block");
        add(trend,"h2",t("Monatsvergleich","Monthly comparison"));
        const tabs=part(trend,"div","measures");
        const graph=part(trend,"div","bars");
        const stamp=m=>new Intl.DateTimeFormat(h.language,{month:"short",year:"numeric"}).format(new Date(m.year,m.month-1,1));
        const range=add(trend,"small",stamp(months[0])+" – "+stamp(months.at(-1)));
        range.className="range";
        const draw=(key,unit)=>{
          for(const btn of tabs.children) btn.setAttribute("aria-pressed",String(btn.dataset.key===key));
          graph.replaceChildren();
          const values=months.map(m=>{
            if(key==="cost") return m[basis]?printCost(rates,resin?m[basis].ml:m[basis].grams,m[basis].minutes)?.total:null;
            if(key==="count") return m.count;
            if(key==="ml") return m.measured?m.ml:null;
            if(key==="grams") return m.weighed?m.grams:null;
            return m.timed?m.minutes/60:null;
          });
          const max=Math.max(.01,...values.filter(finite));
          months.forEach((m,i)=>{
            const col=part(graph,"div","bar");
            const v=values[i];
            const val=finite(v)?(key==="cost"||key==="grams"&&m.estimated?"≈":"")+n(v,key==="cost"?2:1):"—";
            col.title=stamp(m)+" · "+val+unit;
            add(col,"b",val);
            part(col,"div","").style.height=finite(v)&&v>0?Math.max(3,90*v/max)+"px":"0";
            add(col,"small",new Intl.DateTimeFormat(h.language,{month:"short"}).format(new Date(m.year,m.month-1,1)));
          });
        };
        for(const [id,text,unit] of [["count",t("Drucke","Prints"),""],["minutes",t("Zeit (h)","Time (h)")," h"],resin?["ml",t("Harz (ml)","Resin (ml)")," ml"]:["grams",t("Material (g)","Material (g)")," g"]]) {
          const el=button(tabs,"",null,text,()=>draw(id,unit));
          el.dataset.key=id;
        }
        if(rates && totals[basis]) {
          const el=button(tabs,"",null,t("Kosten (€)","Cost (€)"),()=>draw("cost"," €"));
          el.dataset.key="cost";
        }
        draw("count","");
      }
      if(!resin && account?.all) {
        const box=part(charts,"div","paper block");
        add(box,"h2",t("Spulenverbrauch & Kosten","Spool usage & costs"));
        add(box,"p",t("Gebuchte Mengen aller Drucker dieses Kontos","Recorded usage across this account"));
        for(const [k,text] of [["day",t("Heute","Today")],["month",t("Dieser Monat","This month")],["all",t("Gesamt","Total")]]) {
          const r=account[k],row=part(box,"div","bill");
          add(row,"span",text);
          add(row,"span",(r.estimated?"≈ ":"")+n(r.grams)+" g");
          add(row,"b",finite(r.cost)?r.cost.toLocaleString(h.language,{style:"currency",currency:"EUR"})+(r.missing?" *":""):"—");
        }
        if(account.all.missing) add(box,"small",t("* Spulen ohne Preis sind nicht eingerechnet.","* Excludes unpriced spools."));
        if(account.all.cost==null) add(box,"small",t("Kosten erscheinen nach der ersten Buchung mit Spulenpreis.","Cost appears after the first booking with a spool price."));
      }
    } catch {
      if(!charts.isConnected || this.sequence!==generation) return;
      charts.replaceChildren();
      const panel=part(charts,"div","paper block");
      add(panel,"p",t("Statistik nicht verfügbar.","Statistics unavailable.")).role="alert";
      button(panel,"retry","refill",t("Erneut laden","Reload"),()=>this.statistics(p));
    }
  }
}
const styles=`
  /* HA can mount the panel in an auto-height wrapper. Bound the scroll area to the viewport. */
  :host {display:block; height:100vh;
    height:calc(100dvh - var(--safe-area-inset-top,0px) - var(--safe-area-inset-bottom,0px));
    max-height:100%; min-height:0; color-scheme:light; --bg:#f2f5f8; --surface:#fff;
    --ink:#192b40; --muted:#52677b; --border:#dce4ec; --accent:#006e68; --wash:#def5f0;
    --well:#ecf2f7; --jade:#099987; --amber:#e4a247; --red:#ce5265;
    --shadow:0 2px 4px #172a4110; font-family:var(--ha-font-family-body,Roboto,Arial,sans-serif);
    font-size:15px; line-height:1.45; color:var(--ink); font-variant-numeric:tabular-nums;}
  :host([data-theme=dark]) {color-scheme:dark; --bg:#101821; --surface:#1a2634; --ink:#edf5fc; --muted:#adbed1;
    --border:#2c3c4d; --accent:#58dece; --wash:#153d40; --well:#223548; --jade:#29bead; --red:#f47787;}
  @media(prefers-color-scheme:dark) {
    :host(:not([data-theme])) {color-scheme:dark; --bg:#101821; --surface:#1a2634; --ink:#edf5fc; --muted:#adbed1;
      --border:#2c3c4d; --accent:#58dece; --wash:#153d40; --well:#223548; --jade:#29bead; --red:#f47787;}
  }
  * {box-sizing:border-box;min-width:0;}
  .shell {height:100%;position:relative; display:flex; flex-direction:column; background:var(--primary-background-color,var(--bg)); container-type:inline-size;
  }
  .scroller,.preferences {
    --primary-text-color:var(--ink); --secondary-text-color:var(--muted); --ha-card-background:var(--surface);
    --card-background-color:var(--surface); --divider-color:var(--border); --secondary-background-color:var(--well);
    --primary-color:var(--accent); --ha-card-border-width:0px; --ha-card-border-radius:16px;}
  .toolbar,.brand,button,nav,.top,.selection,.summary,.badge,.temperatures,.temperatures span,.quick,.colors,
  .between,.between>span,.slot,.outcome,.legendRow,.measures,.bill {display:flex;align-items:center;}
  .toolbar {flex:none;padding:0 12px;min-height:var(--header-height,56px);gap:20px;
    background:var(--app-header-background-color,var(--surface));color:var(--app-header-text-color,var(--ink));
    border-bottom:1px solid var(--divider-color,var(--border));}
  ha-menu-button {flex:none;}
  button,select {font:inherit;color:inherit;cursor:pointer;background:none;border:0;padding:0;min-height:44px;
    border-radius:11px;gap:8px;justify-content:center;text-align:left;}
  button:disabled {opacity:.55;cursor:default;}
  button:focus-visible,select:focus-visible {outline:3px solid var(--jade);outline-offset:-3px;}
  svg {width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;flex:none;}
  svg.machine {stroke:none;}
  .alerts,.settingsButton {position:relative;flex:none;width:44px;border-radius:50%;}
  .alerts {margin-inline-start:auto;}
  .settingsButton {margin-inline-start:-16px;}
  .toolbar :is(.alerts,.settingsButton):hover {background:color-mix(in srgb,currentColor 10%,transparent);}
  .toolbar :is(.alerts,.settingsButton) svg {width:22px;height:22px;}
  .alerts.unread:after {content:"";position:absolute;top:8px;right:6px;border-radius:50%;width:9px;height:9px;background:var(--jade);}
  .inbox {padding:16px 20px;width:min(460px,94vw);max-height:80dvh;background:var(--surface);color:var(--ink);
    border:1px solid var(--border);border-radius:18px;overscroll-behavior:contain;}
  .readingChoice {display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:44px;}
  .readingChoice input[type=color] {width:40px;height:34px;padding:3px;background:var(--surface);border:1px solid var(--border);border-radius:8px;}
  .photon {padding:20px;overflow-wrap:anywhere;display:grid;gap:14px;}
  .photon h2,.photon p {margin:0;}
  .photon .prefAction {display:flex;align-items:center;gap:8px;min-height:44px;background:var(--wash);border-radius:12px;padding:12px;color:var(--accent);}
  .healthGrid {display:grid;grid-template-columns:repeat(auto-fit,minmax(115px,1fr));gap:7px;margin:12px 0;}
  .healthGrid>div {padding:10px;border-radius:10px;background:var(--wash);overflow-wrap:anywhere;}
  .healthGrid b {display:block;margin-top:3px;font-size:1.04rem;}
  .yamlHint textarea {width:100%;min-height:126px;resize:vertical;font:13px/1.5 monospace;padding:10px;border-radius:10px;border:1px solid var(--border);background:var(--surface);color:inherit;}
  .migration input {display:block;width:100%;margin-top:6px;padding:12px;border-radius:10px;border:1px solid var(--border);background:var(--surface);color:inherit;}
  .extraLayout {margin:10px 0;}
  .profileShare summary,.extraLayout summary {padding:14px 0;cursor:pointer;font-weight:600;}
  .extraLayout label:not(.prefPrinter) {display:flex;align-items:center;gap:12px;min-height:44px;}
  .extraLayout input[type=checkbox] {width:20px;height:20px;accent-color:var(--primary-color);}
  .prefixChoices:not(:empty) {display:flex;flex-wrap:wrap;gap:6px;margin:10px 0;}
  .prefixChoices small {width:100%;}
  .prefixChoices button {max-width:100%;display:flex;align-items:center;gap:6px;font-size:13px;border-radius:12px;padding:8px 10px;background:var(--well);min-height:42px;text-align:start;}
  .prefixChoices button svg {flex:none;width:16px;color:var(--accent);}
  .prefixChoices span {min-width:0;overflow-wrap:anywhere;}
  .mapFilters:not([hidden]) {display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px;}
  .mapFilters button {font-size:13px;border-radius:12px;padding:8px 10px;background:var(--well);min-height:40px;}
  .mapFilters button[aria-pressed=true] {color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);}
  .migration .mapping small {display:block;margin:4px 0;}
  .migration .mapping {padding:10px 0;border-top:1px solid var(--border);}
  .mapping small {display:block;overflow-wrap:anywhere;}
  .preferences[open] {display:flex;flex-direction:column;padding:0;width:min(480px,95vw);
    max-height:90dvh;overflow:hidden;box-shadow:0 12px 48px #08172740;}
  .prefHead {display:flex;align-items:center;gap:4px;padding:8px 10px 8px 20px;border-bottom:1px solid var(--border);}
  .prefHead h2 {flex:1;font-size:19px;}
  .prefHead button {flex:none;color:var(--muted);}
  .prefHead button:first-child {margin-left:-12px;}
  .prefHead [hidden] {display:none;}
  .prefBody {overflow:auto;overscroll-behavior:contain;padding:10px 12px 14px;}
  .prefPage {padding:4px 8px;overflow-wrap:anywhere;}
  .prefPage:has(.prefRow) {padding:0;}
  .prefRow {width:100%;min-height:64px;gap:14px;padding:10px;text-align:start;}
  .prefRow svg:first-child {border-radius:12px;width:40px;height:40px;padding:9px;color:var(--accent);background:var(--wash);}
  .prefRow span {flex:1;}
  .prefRow small {display:block;margin-top:2px;line-height:1.35;}
  .prefRow svg.arrow,.prefAction svg.arrow {width:18px;transform:rotate(-90deg);color:var(--muted);}
  .prefRow[aria-pressed=true],.prefRow:hover,.prefAction:hover {background:var(--well);}
  .prefGroup {color:var(--muted);font-size:13px;font-weight:600;margin:10px 0 0;padding:14px 0 4px;border-top:1px solid var(--border);}
  .prefRow + .prefGroup {padding-inline:10px;}
  .prefPrinter {display:block;color:var(--muted);font-size:13px;margin:0 0 16px;}
  .prefRow + .prefPrinter {margin-top:14px;}
  .prefPrinter input,.prefPrinter select {box-sizing:border-box;min-width:0;min-height:44px;border:1px solid var(--border);border-radius:11px;padding:8px 10px;display:block;margin-top:5px;width:100%;font-size:15px;color:var(--ink);background:var(--well);text-overflow:ellipsis;}
  .prefField {display:flex;align-items:center;justify-content:space-between;gap:16px;min-height:44px;padding:8px 0;}
  .prefField span {color:var(--muted);}
  .prefField b {text-align:end;}
  .prefAction {display:flex;align-items:center;justify-content:center;gap:8px;text-align:center;min-height:44px;width:100%;
    background:var(--wash);color:var(--accent);font-weight:600;text-decoration:none;padding:10px 12px;border-radius:11px;margin:10px 0 0;}
  .prefAction + .prefAction {background:transparent;}
  .toggleRow {width:100%;display:flex;align-items:center;text-align:start;gap:12px;padding:12px 4px;min-height:54px;border-bottom:1px solid var(--border);}
  .toggleRow svg {color:var(--accent);flex:none;}
  .toggleRow span {flex:1;}
  .toggleTrack {width:40px;height:24px;border-radius:20px;display:flex;align-items:center;padding:3px;background:var(--muted);flex:none;}
  .toggleTrack::before {content:"";width:18px;height:18px;border-radius:50%;background:var(--surface);}
  .toggleRow[aria-checked=true] .toggleTrack {background:var(--accent);justify-content:flex-end;}
  .historyBox {padding:10px 12px 12px;background:var(--well);border-radius:14px;margin:12px 0;}
  .trace {margin-top:16px;border-top:1px solid var(--border);padding-top:12px;}
  .trace small,.checkLine small,.mapping small {display:block;line-height:1.55;overflow-wrap:anywhere;}
  .traceButton {display:inline-flex;align-items:center;gap:8px;min-height:44px;background:transparent;color:var(--primary-text-color);font-size:13px;font-weight:600;}
  .traceButton svg {color:var(--accent);width:18px;}
  .checkLine {display:flex;align-items:center;gap:14px;padding:12px 0;border-bottom:1px solid var(--border);}
  .checkLine svg {color:var(--warning-color,#df9b32);width:22px;flex:none;}
  .checkLine.pass svg {color:var(--accent);}
  .compatNote {background:var(--well);padding:10px;border-radius:9px;margin:6px 0;}
  .historyLine {display:grid;grid-template-columns:9px auto 1fr;gap:8px;align-items:baseline;font-size:.84rem;margin-top:12px;line-height:1.5;}
  .historyLine::before {content:"";width:8px;height:8px;border-radius:50%;background:var(--muted);}
  .historyLine.ok::before {background:var(--accent);}
  .historyLine time {font-variant-numeric:tabular-nums;}
  .historyHint {border-inline-start:3px solid var(--accent);padding-inline-start:10px;}
  .detail anyprinthub-card[data-hide~="preview"] > .column > :not(.quick),
  .detail anyprinthub-card[data-hide~="shortcuts"] .quick {display:none;}
  .prefSuccess {color:var(--accent);}
  .preferences .rates input,.preferences .migration input {min-height:44px;font-size:16px;}
  .preferences .rates button[type=submit] {background:var(--accent);color:var(--surface);padding-inline:20px;}
  .preferences .migration .notice {color:var(--accent);background:var(--wash);min-height:44px;text-align:center;border:0;padding:0 12px;}
  .preferences .migration .notice span {flex:none;}
  .inbox::backdrop {background:#080f1c99;}
  .notice {min-height:64px;width:100%;padding:10px 0;border-top:1px solid var(--border);margin-top:8px;gap:12px;}
  .notice span {flex:1;overflow-wrap:anywhere;}
  .notice small {display:block;margin-top:3px;}
  .notice svg,.block h2 svg {color:var(--accent);vertical-align:middle;}
  .notice.problem svg:first-child {color:var(--red);}
  .block h2 svg {margin-right:6px;}
  .rates summary {color:var(--accent);cursor:pointer;padding:12px 0;}
  .rates label {display:flex;align-items:center;justify-content:space-between;font-size:14px;gap:6px;margin-bottom:8px;}
  .rates input {font:inherit;width:40%;border-radius:8px;background:var(--well);color:var(--ink);border:1px solid var(--border);padding:10px;}
  .rates button {margin-top:10px;padding:0 12px;color:var(--accent);background:var(--wash);}
  .version {text-align:end;font-size:12px;opacity:.82;line-height:1.35;}
  .brand {flex:none;font-size:20px;font-weight:var(--ha-font-weight-medium,500);}
  .brand svg {width:30px;height:30px;padding:5px;border-radius:9px;background:#087d76;color:white;}
  nav {flex:none;padding-inline:12px;border-bottom:1px solid var(--divider-color,var(--border));}
  .tab {font-weight:500;font-size:14px;color:var(--secondary-text-color,var(--muted));padding:0 14px;border-radius:0;}
  .tab:hover {background:color-mix(in srgb,currentColor 7%,transparent);}
  .tab[aria-current] {color:var(--primary-color,var(--accent));box-shadow:inset 0 -3px currentColor;}
  .measures button[aria-pressed=true] {background:var(--wash); color:var(--accent);}
  .scroller {flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;}
  main {max-width:1220px;margin:auto;padding:clamp(16px,3.8cqw,42px);}
  .top,.between {justify-content:space-between;gap:12px;}
  .top {margin-bottom:22px;flex-wrap:wrap;}
  h1,h2,p {margin:0;overflow-wrap:anywhere;}
  h1 {font-size:clamp(23px,3cqw,31px);letter-spacing:-.8px;line-height:1.2;outline:none;}
  h2 {font-size:18px;letter-spacing:-.35px;}
  p,small,.model {color:var(--muted);font-size:13px;}
  p {margin:6px 0 12px;}
  .selection {gap:10px;flex-wrap:wrap;max-width:100%;}
  .top:has(select) {justify-content:flex-start;gap:12px 22px;}
  .selection:has(select) {position:relative;min-width:0;}
  .selection svg {position:absolute;left:13px;width:19px;height:19px;color:var(--accent);pointer-events:none;}
  .selection select {padding:0 12px 0 42px;max-width:min(100%,360px);min-height:44px;text-overflow:ellipsis;}
  select {min-width:180px;max-width:100%;padding:0 12px;background:var(--surface);border:1px solid var(--border);font-weight:600;}
  .summary,.badge {gap:7px; color:var(--accent);font-size:13px;font-weight:600;}
  .summary::before,.badge::before {content:"";width:8px;height:8px;border-radius:50%;background:var(--jade);flex:none;}
  .summary.none {color:var(--muted);}
  .summary.none::before {background:var(--muted);}
  .summary.active::before,.busy::before {background:#4794df;}
  .content {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));align-items:start;gap:20px;}
  .overview {align-items:stretch;}
  .overview .tile:only-child {grid-column:1/-1;width:100%;max-width:690px;}
  .paper,.detail {background:var(--surface);border:1px solid var(--border);border-radius:17px;box-shadow:var(--shadow);}
  .tile,.info,.line,.column {display:flex;flex-direction:column;}
  .tile {overflow:hidden;}
  .open {display:grid;grid-template-rows:auto 1fr;grid-template-columns:40% 1fr;gap:16px 21px;flex:1;padding:20px;align-items:center;}
  .aceTag {position:absolute;left:5px;bottom:5px;font-weight:650;font-size:10px;padding:2px 6px;
    background:var(--surface);color:var(--muted);border-radius:6px;border:1px solid var(--border);}
  .frame {position:relative;display:grid;place-items:center;aspect-ratio:1.2;width:100%;border-radius:12px;
    background:radial-gradient(circle,color-mix(in srgb,var(--muted) 18%,transparent) 1px,transparent 1.1px) 0 0/14px 14px,
      linear-gradient(145deg,var(--well),color-mix(in srgb,var(--well),var(--wash) 45%));}
  .frame svg,.frame img {width:90%;height:auto;max-height:210px;object-fit:contain;filter:drop-shadow(0 6px 4px #07172917);}
  .info {align-items:flex-start;gap:9px;}
  .name {display:flex;align-items:center;width:100%;justify-content:space-between;overflow-wrap:anywhere;
    font-size:clamp(19px,2.4cqw,24px);font-weight:650;line-height:1.18;letter-spacing:-.6px;}
  .name svg {color:var(--muted);}
  .badge {padding:4px 10px;background:var(--wash);border-radius:12px;line-height:1.3;}
  .offline .badge {color:var(--muted);background:var(--well);}
  .offline .badge::before {background:var(--muted);}
  .frame>svg:not(.machine) {width:64px;height:64px;color:var(--muted);}
  .offline .frame {filter:grayscale(.85);opacity:.65;}
  .paused::before {background:var(--amber);}
  .temperatures {flex-wrap:wrap;gap:6px 18px;font-size:14px;font-weight:550;}
  .temperatures span,.between>span {gap:5px;}
  .temperatures svg,.line svg {width:17px;height:17px;color:var(--muted);}
  .line {grid-column:1/-1;align-self:end;gap:7px;min-height:26px;justify-content:center;color:var(--muted);font-size:14px;}
  .line .between {flex-wrap:wrap;gap:6px 12px;}
  .job {white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:78%;color:var(--ink);}
  progress {width:100%;height:8px;border:0;border-radius:8px;overflow:hidden;accent-color:var(--jade);background:var(--well);}
  progress::-webkit-progress-bar {background:var(--well);}
  progress::-webkit-progress-value {background:var(--jade);border-radius:8px;}
  .dot {display:inline-block;width:19px;height:19px;background:var(--border);border-radius:50%;
    box-shadow:inset 0 0 0 1px #52667b44,0 0 0 2px var(--surface);flex:none;}
  .colors .dot+.dot {margin-left:-7px;}
  .quick {padding:5px;flex-wrap:wrap;}
  .tile .quick {border-top:1px solid var(--border);}
  .quick button {flex:1;gap:7px;color:var(--muted);font-size:14px;font-weight:550;}
  .quick svg {width:18px;height:18px;}
  .empty {grid-column:1/-1;text-align:center;padding:56px 18px;}
  .empty svg {width:44px;height:44px;margin-bottom:12px;color:var(--accent);}
  .column {gap:16px;}
  .printer {display:block;}
  .printer .detail {border:0;background:transparent;box-shadow:none;}
  .printer .column {gap:12px;min-width:0;}
  .files,.reel {grid-template-columns:minmax(230px, .75fr) 2fr;}
  aside .frame {aspect-ratio:1.65;border-radius:16px 16px 0 0;}
  .fallback .frame {aspect-ratio:16/9;}
  .side,.block {padding:20px;}
  .slot {gap:10px;padding:12px 0;border-bottom:1px solid var(--border);font-size:14px;}
  .slot:last-child {padding-bottom:0;border:0;}
  .slot b {overflow-wrap:anywhere;}
  .slot span:last-child {margin-left:auto;white-space:nowrap;}
  .low {color:var(--red);font-weight:650;}
  .stats {grid-template-columns:1fr 1.1fr;}
  .refresh {width:44px;color:var(--accent);}
  .outcome {gap:clamp(14px,2cqw,30px);margin:18px 0 24px;}
  .ring,.core {display:grid;place-items:center;border-radius:50%;aspect-ratio:1;}
  .ring {width:32%;max-width:132px;}
  .core {width:78%;background:var(--surface);align-content:center;line-height:1.25;}
  .core strong {font-size:clamp(15px,2cqw,22px);}
  .legend {flex:1;}
  .legendRow {gap:8px;margin:6px 0;font-size:14px;}
  .legendRow b {margin-left:auto;}
  .legendRow i {width:10px;height:10px;border-radius:3px;flex:none;}
  .metrics {display:grid;grid-template-columns:repeat(3,1fr);gap:8px;}
  .metrics div {background:var(--well);padding:12px;border-radius:10px;}
  .metrics strong {display:block;overflow-wrap:anywhere;font-size:17px;margin-top:3px;}
  .measures {margin:12px 0;gap:3px;}
  .measures button {flex:1;min-height:38px;font-size:13px;font-weight:600;}
  .bars {display:grid;grid-template-columns:repeat(6,1fr);gap:4px;align-items:end;min-height:142px;
    background:repeating-linear-gradient(to top, transparent 0 32px,var(--border) 32px 33px);}
  .bar {text-align:center;overflow-wrap:anywhere;}
  .bar b {font-weight:500;font-size:12px;}
  .bar div {background:linear-gradient(#23bba8,#068279);margin:5px auto;width:58%;border-radius:6px 6px 2px 2px;}
  .bar small {font-size:12px;}
  .range {display:block;margin-top:12px;}
  .bill {padding:11px 0;border-top:1px solid var(--border);gap:12px;flex-wrap:wrap;font-size:14px;}
  .bill span:first-child {margin-right:auto;}
  .bill b {min-width:20%;text-align:right;}
  .retry {color:var(--accent);font-weight:600;}
  @media(hover:hover) {
    .open:hover .name,.quick button:hover,.tab:hover,.refresh:hover {color:var(--accent);}
    .quick button:hover,.tab:hover,.refresh:hover {background:var(--wash);}
    .open:hover .frame svg {transform:translateY(-2px);}
  }
  @container(max-width:900px) {
    .toolbar {padding-right:10px;}
    .tab {gap:5px;font-size:13px;padding:0 8px;}
    .open {gap:14px;padding:16px;}
    .temperatures {gap:4px 10px;}
    .stats,.printer,.overview {grid-template-columns:1fr;}
    .overview .tile:only-child {max-width:none;}
    .open {grid-template-columns:minmax(112px,32%) 1fr;}
    .files,.reel {grid-template-columns:1fr;}
    .files aside,.reel aside {display:none;}
    .frame svg {max-height:176px;}
  }
  @container(max-width:440px) {
    .toolbar:has(.version) {gap:6px;padding-inline-end:8px;}
    .brand {font-size:16px;gap:6px;}
    .brand svg {width:26px;height:26px;padding:4px;}
    .version {font-size:11px;overflow-wrap:anywhere;}
  }
  @container(max-width:745px) {
    .toolbar {padding-left:4px;gap:12px;}
    .settingsButton {margin-inline-start:-6px;}
    nav {padding-inline:0;}
    .tab {flex:1;flex-direction:column;gap:2px;font-size:clamp(10px,3.2cqw,12px);min-height:49px;padding:4px 0;}
    main {padding-bottom:calc(16px + env(safe-area-inset-bottom));}
    .top {margin-bottom:15px;}
    .selection:has(select),.selection select {width:100%;max-width:100%;}
    .content {gap:14px;}
    .quick button {font-size:13px;}
    .side,.block {padding:15px;}
    .summary {font-size:12px;}
  }
  @container(max-width:440px) {
    .settingsButton {margin-inline-start:-4px;}
  }
  @container(max-width:375px) {
    .toolbar:has(.version) {gap:3px;}
    .brand {font-size:15px;}
    .version {max-width:79px;font-size:10px;}
    .settingsButton {margin-inline-start:-3px;}
  }
  @container(max-width:470px) {
    .top {gap:10px;}
    .selection:has(select) {width:100%;}
    select {width:100%;}
    .open {grid-template-columns:36% 1fr;gap:13px;padding:14px;}
    .quick button {flex-direction:column;gap:3px;font-size:12px;}
    .frame {aspect-ratio:1;}
    .frame:has(.aceTag) {padding-bottom:13px;}
    .aceTag {bottom:2px;left:3px;padding:1px 5px;font-size:9px;}
    .info {gap:6px;}
    .temperatures {font-size:12px;gap:4px 7px;}
    .temperatures svg {width:15px;height:15px;}
    .line,.legendRow {font-size:13px;}
    .tab {font-size:11px;}
    .metrics div {padding:8px;}
    .metrics small,.core small {font-size:11px;}
    .metrics strong {font-size:14px;}
    .bars {gap:2px;}
    .bar b,.bar small {font-size:11px;}
    .badge {font-size:12px;}
  }
`;
if(!customElements.get("anyprinthub-panel")) customElements.define("anyprinthub-panel",AnyPrintHubPanel);
