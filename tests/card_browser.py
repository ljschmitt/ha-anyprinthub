"""Exercise the shipped frontend in a disposable browser with synthetic states."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright


def native_camera(browser, script, origin="https://example.test/"):
    """Run the actual viewer with synthetic video and isolated signaling peers."""
    page = browser.new_page(viewport={"width": 320, "height": 660})
    page.set_default_timeout(4500)
    errors = []
    page.on("pageerror", lambda e: errors.append(e.name))
    page.route("**/*", lambda route: route.abort())
    page.route(origin, lambda route: route.fulfill(content_type="text/html", body="<body></body>"))
    page.goto(origin)
    base = Path("custom_components/anyprinthub")
    page.route("**/viewer.js", lambda route: route.fulfill(content_type="text/javascript", path=base / "viewer.js"))
    page.route("**/agora-4.24.4.js", lambda route: route.fulfill(
        content_type="text/javascript", body="window.sdkLoaded=true;export default window.sdk;"))
    page.add_script_tag(content=script, type="module")
    page.wait_for_function("() => !!customElements.get('anyprinthub-card')")
    page.evaluate("""() => {
      window.card = document.createElement('anyprinthub-card');
      document.body.append(card);
      card.setConfig({entity:"sensor.test"});
      window.calls = [];
      window.next = "agora";
      window.leaves = 0;
      window.track = () => {
        const canvas = document.createElement('canvas');
        const context = canvas.getContext("2d");
        const stream = canvas.captureStream(10);
        setTimeout(() => context.fillRect(0,0,20,20),100);
        return stream.getVideoTracks()[0];
      };
      window.sdk = {setLogLevel(){},disableLogUpload(){},createClient:() => ({
        on(name,cb){this[name]=cb;}, removeAllListeners(){}, async leave(){leaves++;},
        setEncryptionConfig(mode,key,salt){if(mode!=="aes-128-gcm2" || salt.length!==32)throw Error();},
        async join(){
          window.client=this;
          if(window.announceEarly) this["user-published"]({uid:5},"video");
          this.joined=true;
        }, remoteUsers:[{uid:7,hasVideo:true},{uid:5,hasVideo:true}],
        async subscribe(user,type){
          if(!this.joined || user.uid!==5 || type!=="video") throw Error();
          this.attempts=(this.attempts||0)+1;
          if(window.failOnce){window.failOnce=false;throw Error();}
          return {getMediaStreamTrack:track,stop(){}};
        }
      })};
      window.WebSocket = class extends EventTarget {
        constructor(){super(); window.sock=this; this.sent=[]; setTimeout(()=>this.dispatchEvent(new Event('open')),10);}
        close(){this.closed=true;}
        send(payload){this.sent.push(JSON.parse(payload).action);}
        receive(type,body) {this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({
          messageType:type,messagePayload:btoa(JSON.stringify(body))})}));}
      };
      window.RTCPeerConnection = class extends EventTarget {
        constructor(){super(); window.peer=this;}
        close(){this.closed=true;}
        addTransceiver(type,opts){if(type!=="video"||opts.direction!=="recvonly")throw Error();}
        async createOffer(){return {type:"offer"};}
        async setLocalDescription(d){this.localDescription=d;
          this.dispatchEvent(Object.assign(new Event("icecandidate"),{candidate:{}}));}
        async setRemoteDescription(d){this.remoteDescription=d;}
        async addIceCandidate(){if (!this.remoteDescription) throw Error();
          this.dispatchEvent(Object.assign(new Event("track"),{track:track()}));}
      };
      window.show = (admin=true,model="Kobra X",revision="one") => {
        card.hass={language:model==="Kobra X"?"de":"en",user:{is_admin:admin},
          states:{"sensor.test":{entity_id:"sensor.test",state:"online",attributes:{
            anyprinthub:true,device_profile:{model,technology:"fdm",online:true},
            native_camera:{revision,legacy:model==="Kobra 2 Max"}}}},
          callWS:async msg=>{
            calls.push(msg);
            if(next==="delayed")return new Promise(resolve=>window.finish=resolve);
            if(!window.sdkLoaded) throw Error("Camera opened before SDK loaded");
            if(next==="busy"){next="agora";throw {code:"camera_busy"};}
            if(next==="failed")throw {code:"camera_unavailable"};
            return {transport:next,printer_uid:5,encryption_mode:"AES_128_GCM2",encryption_kdf_salt:btoa("x".repeat(32))};
          }};
      };
      show(false);
    }""")
    assert page.locator("button.camera").count() == 0
    page.evaluate("show()")
    button = page.locator("button.camera")
    modal = page.locator("dialog")
    play = modal.locator("button.play")
    if origin.startswith("http:"):
        assert not page.evaluate("window.isSecureContext")
        page.evaluate("""() => {
          window.probes=0;
          window.receiverState="missing";
          card.source.fetchWithAuth=async (path,options)=>{
            if(path!=="/api/anyprinthub/camera" || options.method) throw Error();
            probes++;
            return Response.json({state:receiverState});
          };
        }""")
        button.click()
        assert "HTTPS" not in modal.inner_text() and "Apps öffnen" not in modal.inner_text()
        assert page.evaluate("!probes && !calls.length")
        play.click()
        modal.get_by_role("button", name="Kamera-App installieren").wait_for()
        assert "HTTPS" in modal.inner_text() and "Nabu Casa" in modal.inner_text()
        assert page.evaluate("probes===1 && !calls.length")
        page.evaluate("receiverState='stopped'")
        play.click()
        modal.get_by_role("button", name="Kamera-App starten").wait_for()
        page.evaluate("receiverState='ready'")
        play.click()
        modal.get_by_text("AnyPrintHub Camera bereit", exact=False).wait_for()
        assert page.evaluate("probes===3 && !window.sdkLoaded && !calls.length")
        modal.locator("button.close").click()
        page.evaluate('show(true,"Kobra 3","first");next="busy"')
        button.click()
        assert "HTTPS" not in modal.inner_text() and "Nabu Casa" not in modal.inner_text()
        assert play.is_enabled()
        assert page.evaluate("!window.sdkLoaded && !calls.length")
        page.evaluate("window.rtc=window.RTCPeerConnection;window.RTCPeerConnection=undefined")
        play.click()
        modal.get_by_text("Video module unavailable", exact=False).wait_for()
        assert "HTTPS" in modal.inner_text()
        assert page.evaluate("!window.sdkLoaded && !calls.length")
        page.evaluate("() => {window.RTCPeerConnection=window.rtc;}")
        play.click()
        modal.get_by_text("Waiting for the cloud …").wait_for()
        modal.locator("[data-state=live]").wait_for()
        assert page.evaluate("calls.length===2 && calls.every(c=>c.revision==='first')")
        page.evaluate('window.announceEarly=true;window.failOnce=true;show(true,"Kobra X","second")')
        button.click()
        play.click()
        modal.locator("[data-state=live]").wait_for()
        assert page.evaluate("client.attempts===2 && calls.length===3")
        page.evaluate('client["user-unpublished"]({uid:5},"video")')
        modal.locator("[data-state=loading]").wait_for()
        page.evaluate('client["user-published"]({uid:7},"video");client["user-published"]({uid:5},"video")')
        modal.locator("[data-state=live]").wait_for()
        assert page.evaluate("client.attempts===3 && calls.length===3")
        page.evaluate('show(true,"Kobra 3","third")')
        button.click()
        play.click()
        modal.locator("[data-state=live]").wait_for()
        assert page.evaluate("calls.length===4 && leaves===2")
        page.evaluate('client["user-left"]({uid:7})')
        assert modal.locator("[data-state=live]").count() == 1
        page.evaluate('client["user-left"]({uid:5});next="failed"')
        modal.get_by_text("Reconnect").wait_for()
        assert "camera left" in modal.inner_text() and "HTTPS" not in modal.inner_text()
        play.click()
        modal.get_by_text("Reconnect").wait_for()
        assert "could not provide a camera session" in modal.inner_text()
        page.wait_for_timeout(650)
        assert page.evaluate("calls.length===5")
        page.evaluate('next="busy"')
        play.click()
        modal.get_by_text("Waiting for the cloud …").wait_for()
        modal.locator("button.close").click()
        page.wait_for_timeout(650)
        assert page.evaluate("calls.length===6")
        assert not errors, errors
        page.close()
        return
    page.evaluate("""() => {
      const current = card.source.states["sensor.test"];
      window.ordinary = card.source;
      const coords=[];
      for(let z=0;z<20;z+=.5) {
        coords.push(0,0,z,40,0,z, 40,0,z,40,25,z, 40,25,z,0,25,z, 0,25,z,0,0,z);
      }
      const paths=btoa(String.fromCharCode(...new Uint8Array(new Float32Array(coords).buffer)));
      const tags=btoa(Array.from({length:160},(_,i)=>String.fromCharCode(1+(i>>2),0,i<80?0:1)).join(""));
      const animation={tags,layers:40,mapped:true,colors:{0:[234,110,52],1:[42,205,190]}};
      window.report=patch=>{
        const s=card.source.states["sensor.test"];
        card.hass={...card.source,states:{"sensor.test":{...s,attributes:{...s.attributes,...patch}}}};
      };
      window.objectRequests=0;
      card.hass={...ordinary,states:{"sensor.test":{...current,attributes:{...current.attributes,
        job_name:"Fixture.gcode",job_state:"preheating",native_camera:{revision:"one",job:"object"}}}},
        callWS:async msg=>{
          if(msg.type!=="anyprinthub/files" || msg.action!=="object")throw Error();
          objectRequests++;return {paths,animation};
        }};
    }""")
    button.click()
    canvas = modal.locator("canvas.pathView")
    canvas.wait_for()
    page.wait_for_function("() => card.shadowRoot.querySelector('canvas').width !== 300")
    before = canvas.evaluate("el=>el.toDataURL()")
    canvas.press("ArrowRight")
    page.wait_for_function("img=>card.shadowRoot.querySelector('canvas').toDataURL()!==img", arg=before)
    assert "Vorheizen" in modal.inner_text() and "Slotfarben" in modal.inner_text()
    assert not modal.get_by_text("Foto speichern").is_visible()
    page.evaluate("report({job_state:'printing',job_current_layer:21,job_total_layers:40,progress:35,job_time_remaining:1})")
    assert "Schicht 21 / 40" in modal.inner_text() and "geschätzt" not in modal.inner_text()
    page.wait_for_timeout(160)
    first = canvas.evaluate("el=>el.toDataURL()")
    page.wait_for_timeout(260)
    assert canvas.evaluate("el=>el.toDataURL()") != first
    page.evaluate("report({job_state:'paused'})")
    page.wait_for_timeout(150)
    paused = canvas.evaluate("el=>el.toDataURL()")
    page.wait_for_timeout(220)
    assert "Pausiert" in modal.inner_text() and canvas.evaluate("el=>el.toDataURL()") == paused
    page.evaluate("report({job_state:'printing',job_current_layer:22})")
    assert "Schicht 22 / 40" in modal.inner_text()
    modal.locator(".pathTools button").first.click()
    modal.locator(".pathTools [aria-pressed]").click()
    assert modal.locator(".pathTools [aria-pressed]").get_attribute("aria-pressed") == "false"
    page.evaluate("report({job_current_layer:null,progress:62})")
    assert "62 %" in modal.inner_text() and "geschätzt" in modal.inner_text()
    page.evaluate("report({job_state:'finished',work_state:'free',native_camera:{revision:'one'}})")
    assert "✓ Fertig" in modal.inner_text() and "100 %" in modal.inner_text()
    assert page.evaluate("objectRequests===1 && calls.length===0")
    page.evaluate("report({job_state:'cancelled',last_job_result:'cancelled'})")
    page.evaluate("card.hass=ordinary")
    modal.get_by_text("Modellansicht").wait_for()
    assert canvas.count() == 0
    modal.locator("button.close").click()
    button.click()
    assert "Modellansicht" in modal.inner_text() and "Livebild starten" in modal.inner_text()
    assert modal.evaluate("el=>el.scrollWidth <= el.clientWidth")
    assert page.evaluate("calls.length") == 0
    modal.locator("button.expand").click()
    assert modal.evaluate("el=>el.classList.contains('full')")
    play.click()
    modal.locator('[data-state=live]').wait_for()
    assert page.evaluate("calls.length===1 && calls[0].confirmed && !calls[0].legacy")
    page.evaluate("""() => {
      window.photos=0;
      HTMLAnchorElement.prototype.click=function() {
        if(this.download==="anyprinthub.jpg" && this.href.startsWith("data:image/jpeg")) photos++;
      };
      window.simulatePhase=job_state=>{
        const state=ordinary.states['sensor.test'];
        card.hass={...ordinary,states:{'sensor.test':{...state,attributes:{...state.attributes,job_state,
          native_camera:{revision:"one",job:job_state==="printing"?"object":undefined}}}}};
      };
      simulatePhase("printing");
    }""")
    modal.get_by_role("checkbox").check()
    page.evaluate('simulatePhase("finished");simulatePhase("finished")')
    assert page.evaluate("photos===1 && calls.length===1")
    page.evaluate('client["connection-state-change"]("DISCONNECTED")')
    modal.get_by_text("Erneut verbinden").wait_for()
    assert page.evaluate("leaves===1 && calls.length===1")
    play.click()
    modal.locator('[data-state=live]').wait_for()
    page.evaluate('show(true,"Kobra 2 Max","two")')
    assert page.evaluate("leaves===2") and modal.count() == 0
    page.evaluate('next="legacy_required"')
    button.click()
    play.click()
    modal.get_by_text("Start legacy mode").wait_for()
    assert page.evaluate("calls.length===3")
    page.evaluate('next="kinesis"')
    play.click()
    page.wait_for_function("() => window.sock?.sent.length===2")
    assert page.evaluate("calls[3].legacy && sock.sent.join()==='SDP_OFFER,ICE_CANDIDATE'")
    page.evaluate("""() => {
      sock.receive("ICE_CANDIDATE",{candidate:"demo"});
      sock.receive("SDP_ANSWER",{type:"answer"});
    }""")
    modal.locator('[data-state=live]').wait_for()
    modal.locator("button.close").click()
    assert page.evaluate("peer.closed && sock.closed")
    page.evaluate('next="delayed"')
    button.click()
    play.click()
    page.wait_for_function("() => !!window.finish")
    page.evaluate("""() => {card.remove();finish({transport:"kinesis"});}""")
    assert page.evaluate("peer.closed && sock.closed && calls.length===5")
    assert not errors, errors
    page.close()


def dashboard(browser, origin="https://example.test/"):
    """Serve the actual sidebar modules. Block every non-fixture request."""
    page = browser.new_page(viewport={"width": 1200, "height": 780})
    page.set_default_timeout(4000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(exc.name))
    page.route("**/*", lambda route: route.abort())
    page.route(origin, lambda r: r.fulfill(
        content_type="text/html", body="<!doctype html><style>html,body{margin:0;height:100%;overflow:hidden}</style>"))
    for name in ("panel.js", "anyprinthub-card.js"):
        page.route("**/"+name+"*", lambda route: route.fulfill(content_type="text/javascript",
                   path=Path("custom_components/anyprinthub") / route.request.url.split("/")[-1].split("?")[0]))
    page.goto(origin)
    for asset in ("kobra-3.webp","kobra-x.webp"):
        page.route("**/"+asset, lambda route: route.fulfill(content_type="image/webp",
                   path=Path("custom_components/anyprinthub") / route.request.url.split("/")[-1].split("?")[0]))
    page.evaluate("""() => {
      const first=document.createElement("anyprinthub-panel");
      first.id="direct";
      first.hass={language:"de",states:{},user:{is_admin:true}};
      first.narrow=true;
      document.body.append(first);
    }""")
    page.add_script_tag(url="/anyprinthub-static/panel.js?v=aabbccdd&release=2.0.0-test", type="module")
    page.wait_for_function("() => !!customElements.get('anyprinthub-panel')")
    assert page.locator("#direct .toolbar").is_visible()
    page.evaluate("document.getElementById('direct').remove()")
    page.evaluate("""() => {
      const slots=[[27,194,182],[255,157,49],[241,230,212],[117,124,242]].map((color,i)=>({
        slot:i+1,source:"ace",color,material:i===2?"PETG":"PLA",roll:String(i+1)}));
      const rolls=slots.map((s,i)=>({...s,id:s.roll,name:["Lagune","Mandarine","Creme","Lavendel"][i],
        manufacturer:"Test brand",product:"Rapid PLA+",code:"F-"+i,diameter:1.75,tare:150,
        remaining:[625,85,736,285][i],used:125,used_estimated:true,estimated:true,capacity:1000,threshold:100,price:20}));
      const stat=grams=>({grams,cost:grams*0.02,missing:0,estimated:true});
      const account={day:stat(32),month:stat(285),all:stat(1098)};
      const summary={results:{finished:38,cancelled:4,failed:1},totals:{count:43,minutes:6840,timed:43,
        grams:1098,estimated:true,weighed:39,cost_basis:{grams:1000,minutes:120,count:32}},account,months:[5,9,7,3,7,12].map((count,i)=>({
        year:2025,month:i+1,count,cost_basis:{grams:100,minutes:60,count:1},minutes:count*160,grams:count*24,weighed:count,timed:count}))};
      function device(id,model,active) {
        return {entity_id:id,state:"online",attributes:{
          friendly_name:model,anyprinthub:true,device_profile:{model,technology:"fdm",units:{"0":"ace_1_pro"},online:true},
          cloud_status:"connected",mqtt_status:"ready",mqtt_ready:true,native_camera:{revision:"demo",detected:true},
          nozzle_temperature:active?215:22,nozzle_temperature_unit:"°C",bed_temperature:active?60:21,bed_temperature_unit:"°C",
          print_count:43,total_print_time:410400,total_print_time_unit:"s",
          filament:{ace_spools:{source:"ace",spool_info:slots.map((s,i)=>({
            spool_loaded:true,display_slot:s.slot,local_slot:s.slot,material_type:s.material,color:s.color,
            remaining_g:rolls[i].remaining,capacity_g:1000,low:i===1}))}},
          work_state:active?"busy":"free",...(active?{job_name:"Planetengetriebe.gcode",job_state:"printing",
            progress:68,job_time_remaining:37}:{})}};
      }
      window.calls=[];
      window.source={language:"de",themes:{darkMode:false},user:{is_admin:true},
        entities:{"sensor.two":{device_id:"synthetic"}},
        states:{"sensor.one":device("sensor.one","Kobra 3",true),"sensor.two":device("sensor.two","Kobra X",false)},
        callWS:async m=>{
          calls.push(m);
          if(m.type==="config/entity_registry/list")return ["printer_online","current_status","print_count"].map(key=>({
            platform:"anycubic_ha_integration",entity_id:"sensor.demo_"+key}));
          if(m.type==="anyprinthub/history") return m.statistics?summary:{total:43,saved:43,sync:"ready",
            jobs:["Halter","Lager","Spulenadapter","Deckel","Clip"].map((name,i)=>({name:name+".gcode",minutes:60+i*20,
              amount:25+i,unit:"g",date:"2025-06-11T12:10:00Z",result:i===1?"cancelled":"finished"}))};
          if(m.type==="anyprinthub/spools"&&m.action==="list") return {rolls,slots,revision:"fixture",stats:account};
          if(m.type==="anyprinthub/files"&&m.action==="cloud") return {items:[],space:{total_bytes:100000,used_bytes:5000}};
          throw Error("Unexpected request");
        }};
      window.probes=0;
      source.fetchWithAuth=async (path,options)=>{
        if(path!=="/api/anyprinthub/camera" || options.method) throw Error();
        probes++;
        return Response.json({state:"missing"});
      };
      const demo=source.states["sensor.two"].attributes;
      source.states["sensor.one"].attributes.friendly_name="Anycubic Kobra 3 Combo V2 AnyPrintHub Anycubic Kobra 3 Combo V2";
      demo.friendly_name="Anycubic Kobra X AnyPrintHub Anycubic Kobra X";
      demo.notifications=[{at:"2025-06-11T12:10:00Z",sequence:1,type:"drying_ended",box:1}];
      demo.workbench={filament:"off",extruder:"idle"};
      demo.filament.material_rack_spools={source:"rack",spool_info:demo.filament.ace_spools.spool_info};
      window.panel=document.createElement("anyprinthub-panel");
      panel.hass=source;
      // The HA host is a block without an explicit height.
      const host=document.createElement("ha-panel-custom");
      host.style.display="block";
      document.body.append(host);
      host.append(panel);
    }""")
    assert not page.locator(".cameraIntro").count()
    assert "Nabu Casa" not in page.locator("main").inner_text()
    assert "v2.0.0-test · aabbcc" in page.locator(".toolbar").inner_text()
    assert page.locator(".brand svg").is_visible()
    assert page.locator(".version").evaluate("""el=>{
      const toolbar=el.parentElement.getBoundingClientRect();
      return toolbar.right-el.getBoundingClientRect().right<=16;
    }""")
    nav = page.locator("nav")
    assert nav.bounding_box()["y"] >= page.locator(".toolbar").bounding_box()["height"]

    def fit():
        assert page.evaluate("""() => {
          const root=panel.shadowRoot;
          const nodes=[...root.querySelectorAll(".toolbar,.scroller,main,nav"),...Array.from(root.querySelectorAll("anyprinthub-card"),
            el=>el.shadowRoot.querySelector("dialog .view") || el.shadowRoot.querySelector("ha-card"))];
          return nodes.every(el=>el.scrollWidth<=el.clientWidth+1);
        }""")

    page.locator(".alerts.unread").click()
    assert "Trocknung beendet · ACE 1" in page.locator(".notice").inner_text()
    page.keyboard.press("Escape")
    assert page.locator(".alerts.unread").count() == 0
    assert page.locator(".tile").count() == 2
    assert page.locator(".tile svg.machine image").evaluate_all(
        "items=>items.map(item=>item.href.baseVal.split('/').pop())") == ["kobra-3.webp", "kobra-x.webp"]
    assert "68 %" in page.locator(".tile").first.inner_text()
    assert page.evaluate("calls.length===0")
    fit()
    page.locator(".tile .open").last.click()
    page.locator(".screen .poster").wait_for()
    if origin.startswith("http:"):
        assert page.evaluate("!probes && !calls.length")
        page.locator(".cameraControls button.play").click()
        install = page.get_by_role("button", name="Kamera-App installieren")
        install.wait_for()
        assert "Nabu Casa" in page.locator(".receiverHint").inner_text()
        for width in (1300, 768, 320):
            page.set_viewport_size({"width":width,"height":800})
            fit()
            assert install.evaluate("""button=>{
              const rect=button.getBoundingClientRect(), text=document.createRange();
              text.selectNodeContents(button.lastChild);
              return text.getClientRects().length===1 && rect.height>=44 &&
                button.nextElementSibling.getBoundingClientRect().top>=rect.bottom &&
                button.parentElement.scrollWidth<=button.parentElement.clientWidth;
            }""")
        assert page.evaluate("probes===1 && !calls.length")
        page.evaluate("""() => {
          const slug="990d50b7_anyprinthub_camera", repository="990d50b7";
          const sourceURL="https://github.com/ljschmitt/ha-anyprinthub#feature/anyprinthub-v2-migration";
          window.bad=true;
          let added=false, installed=false, started=false;
          source.fetchWithAuth=async()=>Response.json({state:started?"ready":installed?"stopped":"missing"});
          source.callWS=async m=>{
            calls.push(m);
            if(m.type!=="supervisor/api") throw Error();
            if(m.endpoint==="/addons") return {addons:installed?[{slug,state:"stopped"}]:[]};
            if(m.endpoint==="/store") return {repositories:added?[{slug:repository}]:[]};
            if(m.endpoint==="/store/repositories" && m.data.repository===sourceURL) {added=true;return {};}
            if(m.endpoint==="/store/repositories/"+repository && added)
              return {slug:repository,source:bad?"https://example.invalid/other":sourceURL};
            if(m.endpoint==="/store/addons/"+slug) return {slug,repository,available:true,installed};
            if(m.endpoint==="/jobs/info") return {jobs:[
              {reference:"other",name:"app_manager_install",progress:97},
              {reference:slug,name:"app_manager_install",done:true,progress:100},
              {reference:slug,name:"app_manager_install",done:false,progress:61.5}]};
            if(m.endpoint==="/store/addons/"+slug+"/install"){
              await new Promise(resolve=>window.finishInstall=resolve);
              installed=true;return {};
            }
            if(m.endpoint==="/addons/"+slug+"/start"){started=true;return {};}
            throw Error();
          };
        }""")
        install.click()
        page.get_by_text("Einrichtung nicht abgeschlossen", exact=False).wait_for()
        assert page.evaluate("calls.filter(c=>c.method==='post').length===1")
        page.evaluate("bad=false")
        install.click()
        progress = page.locator(".receiverHint")
        progress.locator("progress").wait_for(state="attached")
        assert progress.locator(".current").inner_text().endswith("App installieren")
        assert progress.locator(".done").count() == 2
        assert not progress.locator("progress").evaluate("bar=>bar.hasAttribute('value')")
        assert not page.locator(".cameraControls button.play").is_visible()
        page.wait_for_function("() => !!window.finishInstall")
        for width in (320, 1300):
            page.set_viewport_size({"width":width,"height":800})
            fit()
            assert progress.evaluate("el=>el.scrollWidth<=el.clientWidth")
        nav.locator("[data-tab=overview]").click()
        page.locator(".tile .open").last.click()
        progress.get_by_text("App installieren", exact=True).wait_for()
        progress.locator("time").filter(has_text="0:00").wait_for(state="hidden", timeout=2500)
        progress.get_by_text("61 %", exact=True).wait_for()
        assert progress.locator("progress").evaluate("bar=>bar.value===61.5 && bar.max===100")
        page.evaluate("finishInstall()")
        page.get_by_text("AnyPrintHub Camera bereit", exact=False).wait_for()
        assert page.evaluate("calls.every(c=>c.type==='supervisor/api')")
        assert page.evaluate("calls.filter(c=>c.method==='post').map(c=>c.endpoint)") == [
            "/store/repositories", "/store/addons/990d50b7_anyprinthub_camera/install",
            "/addons/990d50b7_anyprinthub_camera/start"]
        assert page.get_by_role("button", name="Livebild starten").is_visible()
        assert not errors, errors
        page.close()
        return
    assert "Kobra X" in page.locator(".overviewBox").inner_text()
    assert page.locator(".selection select option:checked").inner_text() == "Anycubic Kobra X"
    assert page.locator(".overviewBox .identity strong").inner_text() == "Anycubic Kobra X"
    assert page.locator(".rackRow .materials").count() == 2
    assert page.locator(".rackRow .materials").evaluate_all("""rows=>{
        const [a,b]=rows.map(r=>r.getBoundingClientRect());
        return a.width>900 && a.x===b.x && a.width===b.width && a.bottom<b.top;
    }""")
    assert "Filament im Extruder" in page.locator(".overviewBox .wbStrip").inner_text()
    assert page.locator(".infoRow details").count() == 2
    page.set_viewport_size({"width": 1200, "height": 510})
    scroller = page.locator(".scroller")
    assert scroller.evaluate("s=>s.scrollHeight>s.clientHeight && s.getBoundingClientRect().bottom<=innerHeight+1")
    for x in (290, 930):
        page.mouse.move(x, 290)
        page.mouse.wheel(0, 170)
        page.wait_for_function("panel.scroller.scrollTop > 0")
        page.mouse.wheel(0, -500)
        page.wait_for_function("panel.scroller.scrollTop === 0")
    page.set_viewport_size({"width": 1200, "height": 780})
    assert not page.locator("main .migrationLink").count()
    gear = page.get_by_role("button", name="Einstellungen", exact=True)
    gear.click()
    prefs = page.locator("dialog.preferences")
    assert prefs.locator(".prefRow").count() == 10
    page.evaluate("""() => {
      source.states["light.example"]={entity_id:"light.example",attributes:{friendly_name:"Example"},state:"on"};
      panel.addEventListener("hass-more-info",e=>window.testLink=e.detail.entityId);
    }""")
    prefs.locator("[data-section=links]").click()
    prefs.locator("select").nth(2).select_option("light.example")
    prefs.get_by_text("Im Browser speichern").click()
    page.locator(".haLinks button").click()
    assert page.evaluate("testLink==='light.example'")
    gear.click()
    prefs.locator("[data-section=layout]").click()
    page.evaluate("""() => {
      const original=source.callWS;
      source.callWS=async m=>{
        if(m.type==="frontend/set_user_data"){window.layoutSaved=m.value;return;}
        if(m.type==="frontend/get_user_data")return {value:layoutSaved};
        return original(m);
      };
    }""")
    prefs.locator(".extraLayout summary").click()
    prefs.locator(".extraLayout select").first.select_option("stack")
    prefs.locator(".extraLayout select").last.select_option("F")
    prefs.locator(".readingChoice input[type=color]").first.fill("#ad3388")
    prefs.locator(".profileShare summary").click()
    prefs.get_by_text("In HA speichern",exact=True).click()
    assert page.evaluate("layoutSaved.view.temp==='F' && !layoutSaved.view.light")
    gear.click()
    prefs.locator("[data-section=layout]").click()
    prefs.locator(".profileShare summary").click()
    prefs.get_by_text("Ansicht aus HA laden",exact=True).click()
    assert "71,6 °F" in page.locator(".overviewBox .metrics").inner_text()
    assert page.locator("[data-arrangement=stack]").count()==1
    gear.click()
    prefs.locator("[data-section=printers]").click()
    prefs.locator(".prefPrinter input").fill("Test printer")
    prefs.locator(".prefPrinter select").last.select_option("sensor.two")
    prefs.get_by_text("Im Browser speichern").click()
    assert "Test printer" in page.locator(".overviewBox .identity").inner_text()
    page.evaluate("""()=>{localStorage.removeItem("anyprinthub.preferences."+source.user.id);
      panel.go("printer","sensor.two");}""")
    gear.click()
    assert page.evaluate("!calls.length && !probes")
    back = prefs.get_by_role("button", name="Zurück", exact=True)
    prefs.locator("[data-section=layout]").click()
    prefs.locator("[data-part=spools]").click()
    assert not page.locator(".rackRow").is_visible()
    prefs.locator("[data-part=preview]").click()
    assert not page.locator(".detail .column > :not(.quick)").first.is_visible()
    assert page.locator(".detail .column > .quick").is_visible()
    prefs.locator("[data-part=shortcuts]").click()
    assert not page.locator(".detail .column > .quick").is_visible()
    prefs.get_by_text("Alle Bereiche anzeigen").click()
    assert page.locator(".rackRow").is_visible()
    back.click()
    prefs.locator("[data-section=printers]").click()
    assert "Kobra X" in prefs.locator("[aria-pressed=true]").inner_text()
    assert prefs.locator("a").get_attribute("href") == "/config/devices/device/synthetic"
    prefs.locator("[aria-pressed=false]").click()
    assert not prefs.locator("a").count()
    back.click()
    prefs.locator("[data-section=cost]").click()
    assert prefs.locator("select").input_value() == "sensor.one"
    for i, value in enumerate(("24", "110", "0.29")):
        prefs.locator("input").nth(i).fill(value)
    page.evaluate("panel.hass={...source,states:{...source.states}}")
    prefs.locator("button[type=submit]").click()
    assert prefs.locator(".prefSuccess").is_visible()
    prefs.locator("select").select_option("sensor.two")
    assert prefs.locator("input").first.input_value() == ""
    prefs.locator("select").select_option("sensor.one")
    assert prefs.locator("input").first.input_value() == "24"
    prefs.get_by_role("button",name="Zurücksetzen").click()
    back.click()
    prefs.locator("[data-section=about]").click()
    assert "aabbcc" in prefs.inner_text() and "2.0.0-test" in prefs.inner_text()
    back.click()
    page.evaluate("""() => {
      window.settingsCalls=[];
      const original=source.callWS;
      source.callWS=async m=>{
        if(m.action==="health")return Object.fromEntries(["1","7","30"].map(d=>[d,{
           seconds:7200,cloud:100,mqtt:99.85,drops:Number(d),reconnects:1,cpu:1.04,ram:452
        }]));
        if(m.type==="backup/info")return {backups:[{date:new Date().toISOString(),homeassistant_included:true}]};
        if(m.action==="check_install")return {database:true,known:true,subscribed:true,cloud:"connected"};
        if(m.type==="search/related")return {automation:["automation.test"]};
        if(m.type==="supervisor/api" && m.method==="get" && m.endpoint==="/addons") {
          settingsCalls.push("app");
          return {addons:[{slug:"local_anyprinthub_camera",version:"0.1.0",state:"started",
            version_latest:"0.2.0",update_available:true}]};
        }
        if(m.type==="anyprinthub/assistant" && m.action==="diagnostics") {
          settingsCalls.push(m.entity_id);
          return {mode:"always",events:[{age_s:130,cloud:"connected",mqtt:"ready"},
            {age_s:12,cloud:"connected",mqtt:"tls_failed"}]};
        }
        return original(m);
      }
      panel.hass=source;
    }""")
    prefs.locator("[data-section=check]").click()
    assert prefs.locator(".checkLine.pass").count()==6
    back.click()
    prefs.locator("[data-section=camera]").click()
    assert "Verfügbar · 0.2.0" in prefs.inner_text()
    assert prefs.locator("a").get_attribute("href") == "/config/app/local_anyprinthub_camera/info"
    back.click()
    prefs.locator("[data-section=diagnostics]").click()
    assert "Verbunden" in prefs.inner_text()
    assert prefs.locator(".historyLine").count()==2
    assert "MQTT-Zertifikat" in prefs.inner_text()
    prefs.locator(".health summary").click()
    prefs.locator(".health [data-days='30']").click()
    assert "99,85 %" in prefs.locator(".healthGrid").inner_text()
    assert "30" in prefs.locator(".healthGrid").inner_text()
    assert prefs.locator(".prefBody").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    with page.expect_download() as downloaded:
        prefs.locator(".prefAction").click()
    assert downloaded.value.suggested_filename == "anyprinthub-diagnostics.json"
    assert page.evaluate("settingsCalls") == ["app","sensor.one","sensor.one"]
    back.click()
    page.keyboard.press("Escape")
    assert gear.evaluate("el=>el.getRootNode().activeElement===el")
    gear.click()
    prefs.locator("[data-section=migration]").click()
    page.locator(".prefixChoices button").click()
    assert page.locator(".migration input").input_value()=="demo"
    page.locator(".migration input").fill("bad prefix")
    assert not page.locator(".prefixChoices button").count()
    page.locator(".migration .notice").click()
    assert "Unterstriche" in page.locator(".migration").inner_text()
    page.evaluate("""() => {
      const original=source.callWS;
      source.callWS=async m=>{
        if(m.type!=="call_service")return original(m);
        if(m.service!=="migrate_entity_ids"||!m.service_data.dry_run) throw Error();
        return {response:{entities:[{state:"occupied",source:"sensor.new",target:"sensor.demo_current_status"},
          {state:"available",source:"sensor.second",target:"sensor.free"},
          {state:"unchanged",source:"sensor.third",target:"sensor.third",original:"sensor.previous",can_restore:true}]}};
      };
    }""")
    page.locator(".migration input").fill("demo")
    page.locator(".migration .notice").click()
    assert "Belegt" in page.locator(".migration .mapping").first.inner_text()
    prefs.locator(".yamlHint summary").click()
    assert "sensor.new" in prefs.locator(".yamlHint textarea").input_value()
    prefs.locator(".yamlHint select").select_option("1")
    assert "available" in prefs.locator(".yamlHint textarea").input_value()
    prefs.locator("[data-filter=review]").click()
    assert "available" in prefs.locator(".compatNote").inner_text()
    prefs.get_by_text("Automationen prüfen",exact=True).click()
    assert "automation.test" in prefs.inner_text()
    prefs.locator("[data-filter=undo]").click()
    assert prefs.locator(".mapping").count()==1
    prefs.get_by_text("Wiederherstellen",exact=True).click()
    assert "sensor.previous" in prefs.locator(".mapping").inner_text()
    prefs.get_by_text("Abbrechen",exact=True).click()
    page.keyboard.press("Escape")
    assert page.evaluate("calls.length===1 && calls[0].type==='config/entity_registry/list'")
    page.evaluate("calls.length=0")
    gear.click()
    prefs.locator("[data-section=filament]").click()
    assert "1.098 g" in prefs.locator(".inventory").inner_text()
    assert "39 von 43" in prefs.locator(".inventory").inner_text()
    assert prefs.locator(".usageBar").count()==1
    prefs.locator(".usageChart select").select_option("id")
    assert prefs.locator(".usageBar").count()==4
    prefs.locator(".shopping summary").click()
    assert "Mandarine" in prefs.locator(".shopping").inner_text()
    prefs.get_by_role("button", name="Rollen",exact=True).click()
    assert "Verbraucht ≈ 125 g" in prefs.locator(".rollRow").first.inner_text()
    prefs.locator(".rollSearch").fill("Test brand")
    assert prefs.locator(".rollRow:visible").count()==4
    prefs.locator(".rollSearch").fill("F-0")
    assert prefs.locator(".rollRow:visible").count()==1
    prefs.locator(".rollRow").first.click()
    prefs.get_by_role("button", name="Rolle bearbeiten").click()
    assert prefs.locator("[name=remaining]").input_value()=="625"
    assert prefs.locator("[name=price]").input_value()=="20"
    assert prefs.locator("[name=threshold]").input_value()=="100"
    assert prefs.locator("[name=manufacturer]").input_value()=="Test brand"
    assert prefs.locator("[name=manufacturer]").evaluate("el=>el.list.options.length>5")
    prefs.locator("[name=code]").fill("f-1")
    assert not prefs.locator("[name=code]").evaluate("el=>el.checkValidity()")
    prefs.locator("[name=code]").fill("my-1")
    prefs.locator(".rollForm summary").click()
    prefs.locator(".rollForm details input").fill("789")
    prefs.locator(".weighApply").click()
    assert prefs.locator("[name=remaining]").input_value()=="639"
    assert page.evaluate("calls.length===2 && calls[0].action==='list' && calls[1].statistics===true")
    page.keyboard.press("Escape")
    page.evaluate("calls.length=0")
    page.set_viewport_size({"width":320,"height":555})
    page.evaluate("""() => {
      panel.hass={...source,callWS:async m=>{
        if(m.type==="anyprinthub/spools" && m.action==="list")
          return {rolls:[],slots:[{slot:1,source:"rack",material:"PLA"}],stats:{all:{grams:0}}};
        if(m.type==="anyprinthub/history" && m.statistics)return {totals:{count:0}};
        throw Error();
      }};
    }""")
    gear.click()
    prefs.locator("[data-section=filament]").click()
    prefs.get_by_text("Lagerrolle anlegen").click()
    assert prefs.locator("[name=material]").input_value()=="PLA"
    prefs.get_by_text("‹ Zurück").click()
    prefs.get_by_role("button", name="Fach auswählen").click()
    prefs.locator(".rollRow").first.click()
    prefs.get_by_role("button", name="Neue Rolle anlegen").click()
    assert prefs.locator("[name=capacity]").input_value()=="1000"
    assert prefs.locator(".prefBody").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    page.keyboard.press("Escape")
    page.evaluate("panel.hass=source")
    page.set_viewport_size({"width":1200,"height":780})
    fit()
    page.locator("select").first.select_option("sensor.one")
    assert "Planetengetriebe" in page.locator(".overviewBox").inner_text()
    nav.locator("[data-tab=reel]").click()
    page.locator(".rollRow").first.wait_for()
    fit()
    page.locator(".rollRow").first.click()
    page.evaluate("panel.hass={...source,states:{...source.states}}")
    assert page.evaluate("calls.length===1 && calls[0].action==='list'")
    nav.locator("[data-tab=files]").click()
    page.locator(".fileDrop").wait_for()
    fit()
    page.evaluate("panel.hass={...source,states:{...source.states}}")
    assert page.evaluate("calls.length===2 && calls[1].action==='cloud'")
    nav.locator("[data-tab=stats]").click()
    page.locator(".ring").wait_for()
    assert page.locator(".bar").count() == 6 and "88 %" in page.locator(".ring").inner_text()
    assert "21,96" in page.locator(".bill").last.inner_text()
    page.locator(".measures button").last.click()
    assert "288" in page.locator(".bar").last.inner_text()
    page.locator(".rates summary").click()
    for i, value in enumerate(("20", "100", "0.30")):
        page.locator(".rates input").nth(i).fill(value)
    page.locator(".rates button").first.click()
    page.locator(".measures [data-key=cost]").click()
    assert "20,06" in page.locator(".stats .column").inner_text()
    assert "2,03" in page.locator(".bar").last.inner_text()
    assert "0,53" in page.locator(".record .sliceInfo").first.inner_text()
    fit()
    for width in (768, 320):
        page.set_viewport_size({"width":width,"height":700})
        page.evaluate("panel.hass={...source,themes:{darkMode:true}}")
        for tab in ("overview","printer","reel","files","stats"):
            nav.locator("[data-tab="+tab+"]").click()
            fit()
    import io
    import struct
    import json
    from zipfile import ZipFile, ZIP_DEFLATED
    pm = bytearray(256)
    struct.pack_into("<12s7I", pm, 0, b"ANYCUBIC", 518, 8, 64, 0, 0, 0, 144)
    struct.pack_into("<12sI6f", pm, 64, b"HEADER", 48, 20, .05, 2.5, 1, 25, 4)
    struct.pack_into("<12sII", pm, 144, b"LAYERDEF", 80, 10)
    buf = io.BytesIO()
    profile = {"machine_type":{"name":"Photon Mono M7 Pro"}, "machine_extern":{"active_resins":["sample"],
        "user_resins":[{"property":{"name":"sample"},"slicepara":{
            "zthick":.05, "exposure_time":2.5, "off_time":1, "bott_time":25, "bott_layers":1}}]}}
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("anycubic_photon_resins.pwsp", json.dumps(profile))
        z.writestr("layers_controller.conf", "{}")
        z.writestr("layer_images/layer_0.pwszImg", "fixture")
    for model, ext, payload in [("M5s","pm5s",bytes(pm)), ("M7 Pro","pwsz",buf.getvalue())]:
        page.evaluate("""model=>{
          const one=source.states["sensor.one"];
          const attributes={...one.attributes,friendly_name:"Photon Mono "+model,device_profile:{model:"Photon Mono "+model,technology:"resin"}};
          panel.hass={...source,states:{"sensor.one":{...one,attributes}}};
          panel.go("files","sensor.one");
        }""", model)
        choose=page.locator(".photon input")
        for content in [b"invalid",payload]:
            choose.set_input_files({"name":"test."+ext,"mimeType":"application/octet-stream","buffer":content})
            page.locator(".photon .prefAction:enabled").wait_for()
            if content==payload:
                assert "2,5 s" in page.locator(".photon .healthGrid").inner_text()
                assert "Spulen" not in page.locator(".files aside").inner_text()
            else:
                assert "nicht eindeutig" in page.locator(".photon").inner_text()
            fit()
    page.evaluate("""() => {
      const one=source.states["sensor.one"];
      const attributes={...one.attributes,native_camera:null,device_profile:{model:"Photon Mono M7 Max",technology:"resin",
        observation_only:true},friendly_name:"Photon Mono M7 Max",job_current_layer:8,job_total_layers:40,
        job_on_time:1.525,job_bottom_layers:5,resin_ml:25};
      panel.hass={...source,states:{"sensor.one":{...one,attributes}}};
      panel.go("overview","sensor.one");
    }""")
    assert not nav.locator("[data-tab=files],[data-tab=reel]").count()
    assert "Schicht 8 / 40" in page.locator(".tile").inner_text()
    assert "°C" not in page.locator(".tile").inner_text()
    nav.locator("[data-tab=printer]").click()
    assert "1,525 s" in page.locator(".exposure").inner_text()
    assert not page.locator(".rackRow .materials").count()
    nav.locator("[data-tab=stats]").click()
    assert "Harz (€/l)" in page.locator(".rates").text_content()
    gear.click()
    assert not prefs.locator("[data-section=filament]").count()
    prefs.locator("[data-section=cost]").click()
    assert "Harz (€/l)" in prefs.inner_text()
    page.keyboard.press("Escape")
    assert not page.locator(".bill").count()
    fit()
    assert page.evaluate("""calls.every(m=>!m.confirmed && (m.type==='anyprinthub/history' ||
      (m.type==='anyprinthub/files' && m.action==='cloud') ||
      (m.type==='anyprinthub/spools' && m.action==='list')))""")
    page.evaluate("""() => {
      const one=source.states['sensor.one'];
      panel.hass={...source,language:"en",user:{is_admin:false},states:{'sensor.one':{...one,state:'offline'}}};
    }""")
    assert not nav.locator("[data-tab=files],[data-tab=reel]").count()
    page.locator(".brand").click()
    assert nav.locator("[data-tab=overview]").get_attribute("aria-current") == "page"
    assert page.locator(".tile").count()==1 and "Offline" in page.locator(".tile").inner_text()
    page.set_viewport_size({"width":320,"height":520})
    page.get_by_role("button",name="Settings",exact=True).click()
    assert not prefs.locator("[data-section=migration],[data-section=camera],[data-section=filament]").count()
    prefs.locator("[data-section=diagnostics]").click()
    assert not prefs.locator(".prefAction").count()
    assert prefs.locator(".prefBody").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    page.keyboard.press("Escape")
    assert not page.locator("progress").count()
    page.evaluate("panel.hass={...source,language:'en',states:{}}")
    assert "No printers available" in page.locator("main").inner_text()
    assert not errors, errors
    page.close()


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
        page.evaluate("""() => {
          const slots = start => [0,1,2,3].map(i => ({local_slot:i+1,display_slot:start+i,
            color:[255, 255-i, 240],material_type:"PLA Silk",spool_loaded:true}));
          const rack = slots(1), first = slots(4), second = slots(8);
          rack[3] = {local_slot:4,reserved_by_ace:true,display_slot:null};
          first[0].fed = true;
          first[0].consumables_percent = 0;
          first[1].consumables_percent = 100;
          first[2].consumables_percent = 101;
          first[3].spool_loaded = false;
          second[0].spool_loaded = null;
          second[1].material_type = "<img>";
          window.inventory = {material_rack_spools:{source:"internal",spool_info:rack},
            ace_spools:{spool_info:first},secondary_ace_spools:{spool_info:second}};
          display("de","online",{filament:inventory,ace_temperature:25,ace_temperature_unit:"°C",
            ace_humidity:32,ace_humidity_unit:"%",dry_status_is_drying:true,
            dry_status_target_temperature:50,dry_status_remaining_time:180});
        }""")
        trays = card.locator(".materials")
        assert trays.count() == 3 and trays.first.locator(".link").count() == 1
        assert trays.locator(".slot b").all_text_contents() == ["1","2","3","↳","4","5","6","7","8","9","10","11"]
        first = trays.nth(1)
        assert all(t in first.inner_text() for t in
                   ("Eingezogen · 4", "0 %", "100 %", "Leer", "25 °C", "32 %", "50 °C", "3 h"))
        assert first.locator(".measured").count() == 2 and "101 %" not in first.inner_text()
        assert first.locator(".fed b").inner_text() == "4"
        assert "RGB 255, 255, 240" in first.locator(".fed").get_attribute("aria-label")
        assert trays.last.locator(".unknown").count() == 1
        assert not trays.locator("button,img").count()
        modal = page.locator("dialog")
        page.evaluate("""() => {
          window.profileCalls=[];
          const slots=[1,2,3,4].map(n=>({display_slot:n,local_slot:n,spool_loaded:true,
            color:[12,20,30],material_type:"PLA",box_id:-1}));
          const values={material:"PLA",brand:"anycubic",colors:[[12,20,30,255]],color:[12,20,30],icon:0};
          display("de","online",{device_profile:{model:"Kobra X",technology:"fdm"},
            workbench:{slot_profiles:{"-1/3":values,"-1/4":values}},
            filament:{material_rack_spools:{source:"internal",box_id:-1,spool_info:slots}}});
          card.hass={...card.source,user:{is_admin:true},callWS:async data=>{
            profileCalls.push(data);
            if(data.action==="apply")return {verified:true};
            return {values,profiles:{anycubic:["PLA","PLA High Speed"],generic:["PETG"]},reference:{"PLA High Speed":220},
                revision:data.slot===3?"demo":null,reason:"locked",roll:{remaining:532,price:18,used:40,capacity:750}};
          }};
        }""")
        trays.first.locator('[data-ace="0-3"]').click()
        modal.locator(".materialForm select").first.wait_for()
        assert "532 g" in modal.inner_text() and "40 g" in modal.inner_text()
        modal.locator("select").nth(1).select_option("PLA High Speed")
        assert "220 °C" in modal.inner_text()
        modal.locator("select").nth(2).select_option("gradient")
        modal.locator(".tintList input[type=text]").last.fill("#0077aa")
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        modal.locator("button.primary").click()
        assert page.evaluate("profileCalls.length===1")
        modal.locator("button.primary").click()
        assert page.evaluate("profileCalls[1].box===-1 && profileCalls[1].slot===3 && profileCalls[1].profile.colors[1][2]===170")
        page.keyboard.press("Escape")
        trays.first.locator('[data-ace="0-4"]').click()
        modal.locator("select").last.select_option("clear")
        assert "Vorschau" in modal.inner_text() and not modal.locator("button.primary").count()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          Object.assign(inventory.ace_spools,{source:"ace",box_id:0,auto_feed:false});
          Object.assign(inventory.secondary_ace_spools,{source:"ace",box_id:1,auto_feed:true});
          window.calls=[];
          window.showAce = (revision,language="de") => {
            display(language,"online",{filament:inventory,dry_status_is_drying:false,secondary_dry_status_is_drying:true,
              ace_control:{revision,idle:true,materials:["PLA","PETG"],feedback:{box:1,slot:2,action:"edit",status:"confirmed"},presets:[null,{temperature:50,minutes:120},null,null],
                boxes:{0:{dry:true,refill:true,edit:[2],retract:[1]},1:{stop:true,feed:[2],edit:[2]}}}});
            card.source.user={is_admin:true};
            card.source.callWS=async data => calls.push(data);
          };
          showAce("a");
        }""")
        modal = page.locator("dialog")
        assert not trays.first.locator("button").count()
        assert first.locator("button.slot").count() == 2
        assert first.get_by_role("switch").get_attribute("aria-checked") == "false"
        first.get_by_role("switch").click()
        modal.locator("button.back").click()
        assert not page.evaluate("calls.length")
        first.locator("button.bed").click()
        assert modal.locator(".presets button").count() == 4
        modal.locator(".presets button").nth(1).click()
        fields = modal.locator("input")
        assert [i.input_value() for i in fields.all()] == ["50","120"]
        fields.first.fill("99")
        assert modal.locator("button.bed").is_disabled()
        fields.first.fill("45")
        modal.locator("button.save").click()
        assert not page.evaluate("calls.length")
        modal.locator("button.yes").click()
        assert page.evaluate("calls[0].args") == {"number":2,"setting":{"temperature":45,"minutes":120}}
        page.keyboard.press("Escape")
        first.locator("button.bed").click()
        modal.locator("button.bed").click()
        page.evaluate('showAce("b")')
        assert "geändert" in modal.inner_text()
        modal.locator("button.yes").click()
        assert page.evaluate("calls.length") == 1
        trays.last.locator("button.slot").click()
        assert not modal.locator("img").count()
        modal.locator("select").select_option("PETG")
        assert "Rolle, Hersteller & Restmenge" in modal.inner_text()
        modal.locator(".palette button").first.click()
        assert "Weiß" in modal.locator(".customColor").inner_text()
        assert modal.evaluate("(el) => el.scrollWidth <= el.clientWidth && el.querySelector('.view').scrollWidth <= el.querySelector('.view').clientWidth")
        modal.locator("button.color").click()
        assert "Slot 9" in modal.inner_text() and "Fach 2" in modal.inner_text()
        modal.locator("button.yes").click()
        assert page.evaluate("calls[1].args") == {"slot":2,"material":"PETG","color":[246,245,238]}
        assert page.evaluate("calls[1].box") == 1
        page.keyboard.press("Escape")
        page.evaluate('showAce("c","en")')
        trays.last.locator("button.slot").click()
        modal.locator("button.down").click()
        assert "Finish" in modal.inner_text() or "finish" in modal.inner_text()
        modal.locator("button.yes").click()
        assert page.evaluate("calls[2].action") == "feed"
        page.keyboard.press("Escape")
        trays.last.locator("button.stop").click()
        modal.locator("button.yes").click()
        assert page.evaluate("calls[3].action") == "stop" and page.evaluate("calls[3].box") == 1
        page.keyboard.press("Escape")
        assert "Bay 2 · Material · Confirmed" in trays.last.inner_text()
        page.evaluate("""() => {
          card.source.callWS=async m=>{
            if(m.type!=="anyprinthub/spools" || m.action!=="list") throw Error();
            return {slots:[{slot:9,box:1,local_slot:2,source:"ace",material:"PLA",color:[255,255,255]}],rolls:[]};
          };
        }""")
        trays.last.locator("button.slot").click()
        modal.get_by_text("Spool, brand & balance").click()
        modal.get_by_text("New spool").wait_for()
        assert "ACE 2 · Bay 2 · Slot 9" in modal.inner_text()
        page.keyboard.press("Escape")
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""() => {
          inventory.ace_spools.spool_info.forEach((s,i)=>s.material_type=i===1?"PETG":i===2?"PLA High Speed":"PLA");
          showAce("guide");
        }""")
        first.locator("button.bed").click()
        assert "Mischbestückung" in modal.inner_text()
        modal.locator(".dryGuide button").click()
        assert [i.input_value() for i in modal.locator("input").all()] == ["50","480"]
        modal.locator("input").first.fill("55")
        assert "Slicer-Richtwert" in modal.inner_text()
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          display("de","online",{job_state:"preheating",job_phase:"nozzle_heating",nozzle_temperature:178,
            workbench:{phase_target:"210",assist:{jam:true,remaining:false},firmware:{
              printer:{current:"1.2",target:"1.3",needed:true},ace0:{stage:"install",progress:0,current:"2.0"}}}});
        }""")
        assert "178 / 210 °C" in card.locator(".phase").inner_text()
        card.locator(".guide summary").click()
        assert "Filamentstau" in card.inner_text() and "1.2 → 1.3" in card.inner_text()
        assert "Installation · 0 %" in card.inner_text()
        assert not card.locator(".reviewFirmware").count()
        page.evaluate("""()=>{
          display("de","online",{work_state:"free",mqtt_ready:true,workbench:{firmware:{
            printer:{current:"1.2",target:"1.3",needed:true}}}});
          window.otaCalls=[];
          card.hass={...card.source,user:{is_admin:true},callWS:async m=>{
            otaCalls.push(m.action);
            return m.action==="firmware_review"?{unit:m.unit,current:"1.2",target:"1.3",revision:"mock"}:{accepted:true};
          }};
        }""")
        if not card.locator(".guide").evaluate("e=>e.open"):
            card.locator(".guide summary").click()
        card.locator(".reviewFirmware").click()
        assert modal.locator(".destructive").is_disabled()
        assert page.evaluate("otaCalls")==["firmware_review"]
        modal.locator("input").check()
        modal.locator(".destructive").click()
        assert "angenommen" in modal.inner_text()
        assert page.evaluate("otaCalls")==["firmware_review","firmware_install"]
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          display("de","online",{job_state:"printing",job_time_remaining:37,job_eta_source:"slicer",
            workbench:{assist_available:true,ai_available:true,flush:0,queue:true,assist:{jam:true,refill:false}}});
          window.prefRequests=[];
          card.hass={...card.source,user:{is_admin:true},callWS:async data=>{
            prefRequests.push(data);
            if(data.action==="apply") return {verified:false};
            if(data.group==="queue") return {items:[{name:"<script>",progress:0,print_status:4}]};
            if(data.group==="ai") return {values:{foreign:true,foreign_level:1},reason:"extended"};
            return {values:data.group==="flush"?{flush:0}:{jam:true},revision:"mock"};
          }};
        }""")
        assert "≈ 00:37 h" in card.inner_text() and "Slicer" in card.inner_text()
        assert "Nachfüllen" not in card.locator(".guide").inner_text()
        card.locator(".pref-assist").click()
        modal.locator(".prefRow button").click()
        assert "Schutz ausschalten" in modal.inner_text() and page.evaluate("prefRequests.length===1")
        page.keyboard.press("Escape")
        card.locator(".pref-queue").click()
        assert "<script>" in modal.inner_text() and not modal.locator("script").count()
        page.keyboard.press("Escape")
        card.locator(".pref-ai").click()
        assert "Nur Anzeige" in modal.inner_text() and "Fremdkörper" in modal.inner_text()
        assert not modal.locator(".prefBody button").count()
        page.keyboard.press("Escape")
        card.locator(".pref-flush").click()
        modal.locator("input").press("ArrowRight")
        assert modal.locator("output").inner_text()=="10"
        assert modal.evaluate("e=>e.scrollWidth<=e.clientWidth")
        modal.locator(".prefBody button.primary").click()
        modal.locator(".prefBody button.primary").click()
        assert "Keine Bestätigung" in modal.inner_text()
        assert page.evaluate("prefRequests.filter(x=>x.action==='apply' && x.field==='flush' && x.value===10).length===1")
        page.keyboard.press("Escape")
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""() => {
          display("en","online",{job_state:"printing",job_phase:"printing",mqtt_subscribed:true,
            hardware_control:{items:{},printing:true},workbench:{part_skip:true}});
          window.partRequests=[];
          card.hass={...card.source,user:{is_admin:true},callWS:async data=>{
            partRequests.push(data);return {items:["First","Second","Third"],skipped:[0],revision:"mock"};
          }};
        }""")
        card.locator(".partOpen").click()
        choices = modal.locator(".partPicker input")
        assert choices.first.is_checked() and choices.first.is_disabled()
        choices.nth(1).click()
        choices.nth(2).click()
        assert modal.locator(".partPicker button.primary").is_disabled()
        choices.nth(2).click()
        modal.locator(".partPicker button.primary").click()
        assert "Skip permanently" in modal.inner_text() and page.evaluate("partRequests.length===1")
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          window.sent=[];
          window.showHardware = (revision,language="de",busy=false) => {
            const items={
              camera_light:{current:null,type:3},box_light:{current:true,type:2},
              printhead_light:{current:null,type:1,last:false,reported_at:"2025-01-01T10:00:00Z"},
              nozzle_selection:{current:"steel_04",options:["steel_04","steel_06","steel_08","brass_02","brass_025","brass_04","brass_06","brass_08"]},
              build_plate_selection:{current:"low_temperature_plate",options:["textured_pei_plate","smooth_transfer_plate","low_temperature_plate"]}
            };
            if (busy) {
              items.nozzle_selection.locked=items.build_plate_selection.locked="busy";
              items.target_nozzle_temp={current:205,min:175,max:260};
              items.target_hotbed_temp={current:55,min:30,max:90};
              items.fan_speed_pct={current:40,min:0,max:100};
              items.print_speed_mode={current:1,options:{"1":"Normal","4":"Fast"}};
            }
            display(language,"online",{hardware_control:{revision,items,printing:busy},
              workbench:{calibration:"running",step:"auto_leveling",remaining:"12",extruder:"extruding",channel:"0",
                video:"initFailed",issue:{code:123,de:{text:"Kamera prüfen",url:"https://example.test/invalid"},
                  en:{text:"Check camera",url:"https://wiki.anycubic.com/en/camera"}}}});
            card.source.callWS=async data => sent.push(data);
          };
          showHardware("one");
        }""")
        assert "Nivellierung" in card.locator(".wbStrip").inner_text()
        assert "Start fehlgeschlagen" in card.locator(".wbStrip").inner_text()
        assert "Kamera prüfen" in card.locator(".wbIssue").inner_text()
        assert not card.locator(".wbIssue a").count()
        controls = card.locator(".hardware")
        assert controls.locator("button").count() == 5 and "Status unbekannt" in controls.inner_text()
        assert "Zuletzt Aus" in controls.locator('[data-control="printhead_light"]').inner_text()
        controls.locator('[data-control="nozzle_selection"]').click()
        assert modal.locator(".part.steel").count() == 3 and modal.locator(".part.brass").count() == 5
        assert modal.locator('[aria-current="true"]').is_disabled()
        modal.get_by_role("button", name="Messing · 0,25 mm").click()
        assert "0,25 mm" in modal.inner_text() and "0,4 mm" in modal.inner_text()
        assert not page.evaluate("sent.length")
        page.evaluate('showHardware("two")')
        assert "geändert" in modal.inner_text()
        page.keyboard.press("Escape")
        controls.locator('[data-control="build_plate_selection"]').click()
        assert modal.locator(".part").count() == 3
        assert modal.locator(".low_temperature_plate").count() == 1
        modal.locator(".hwChoices button").first.click()
        modal.locator("button.yes").click()
        assert page.evaluate("sent[0].value") == "textured_pei_plate"
        page.keyboard.press("Escape")
        controls.locator('[data-control="camera_light"]').click()
        modal.locator(".hwChoices button").last.click()
        modal.locator("button.yes").click()
        assert page.evaluate("sent[1].value") is False
        page.keyboard.press("Escape")
        page.evaluate('showHardware("three","en",true)')
        assert "Check camera" in card.locator(".wbIssue").inner_text()
        assert card.locator(".wbIssue a").get_attribute("href") == "https://wiki.anycubic.com/en/camera"
        assert controls.locator('[data-control="build_plate_selection"]').is_disabled()
        assert controls.locator('[data-control="nozzle_selection"]').is_disabled()
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        controls.locator('[data-control="target_nozzle_temp"]').click()
        number = modal.locator('input[type="number"]')
        number.fill("261")
        assert modal.locator("button.primary").is_disabled()
        number.fill("214")
        modal.locator("button.plus").click()
        assert number.input_value() == "215"
        assert modal.evaluate("el=>el.scrollWidth<=el.clientWidth && el.querySelector('.view').scrollWidth<=el.querySelector('.view').clientWidth")
        modal.locator("button.primary").click()
        assert "215 °C" in modal.inner_text()
        modal.locator("button.yes").click()
        assert page.evaluate("sent[2]") == {"type":"anyprinthub/hardware","action":"target_nozzle_temp",
            "value":215,"revision":"three","confirmed":True,"entity_id":"sensor.test"}
        page.keyboard.press("Escape")
        controls.locator('[data-control="print_speed_mode"]').click()
        modal.get_by_role("button",name="Fast · 4",exact=True).click()
        modal.locator("button.yes").click()
        assert page.evaluate("sent[3].value") == 4
        page.keyboard.press("Escape")
        controls.locator('[data-control="fan_speed_pct"]').click()
        modal.locator('input[type="range"]').fill("45")
        assert modal.locator('input[type="number"]').input_value() == "45"
        page.keyboard.press("Escape")
        assert page.evaluate("sent.length") == 4
        page.evaluate("""() => {
          inventory.material_rack_spools.spool_info[3]={display_slot:4,local_slot:4,spool_loaded:true,material_type:"TPU"};
          display("en","online",{filament:{material_rack_spools:inventory.material_rack_spools}});
        }""")
        assert trays.count() == 1 and "Internal rack" in trays.inner_text() and "TPU" in trays.inner_text()
        assert not trays.locator(".link").count() and trays.locator(".slot b").last.inner_text() == "4"
        page.evaluate('display("en","offline",{filament:inventory})')
        assert not trays.count() and "TPU" not in card.inner_text()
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
        page.evaluate("""display("de","online",{job_state:"printing",job_name:"Testteil.3mf",progress:42,
            job_time_elapsed:84,job_time_remaining:116,job_eta:"2031-02-14T18:42:00Z",
            job_current_layer:126,job_total_layers:300,print_speed_pct:110,job_speed_mode:"Standard",
            fan_speed_pct:80,aux_fan_speed_pct:0,box_fan_level:2})""")
        content = card.locator(".run").inner_text()
        assert all(t in content for t in ("Testteil.3mf", "126 / 300", "01:24 h", "01:56 h", "Fertig um",
                                          "110 % · Standard", "80 %", "0 %", "Stufe 2"))
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""display("en","online",{job_state:"paused",job_name:"<img>",job_speed_mode:"3",
            job_eta:"2031-02-14T18:42:00Z",job_time_remaining:0})""")
        assert "Mode 3" in card.inner_text() and "Paused" in card.inner_text()
        assert "Est. finish" not in card.inner_text() and page.locator("img").count() == 0
        page.evaluate("""display("de","online",{work_state:"free",job_state:"finished",
            job_name:"Testteil.3mf",progress:100,job_time_elapsed:200})""")
        assert not card.locator(".run").count() and "Letzter Druck · Fertig" in card.inner_text()
        assert "Testteil" not in card.inner_text()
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
        page.evaluate("""() => {
          window.profile = {model:"Kobra X",model_id:"20030",firmware:"1.2.3",technology:"fdm",
            holder:"internal",units:{"0":"ace_2_pro"},slots:7,online:true,camera:false,
            functions:["multi_color_box","auto_leveler","video_light","vibration_compensation","unknown"]};
          display("de","online",{device_profile:profile});
        }""")
        panel = page.locator("details.profile")
        assert not panel.evaluate("el=>el.open")
        assert card.locator("header svg.gantry").count() == 1
        panel.locator("summary").focus()
        page.keyboard.press("Enter")
        assert panel.locator("summary").bounding_box()["height"] >= 44
        assert panel.locator(".equipment dd svg.no").count() == 1
        assert panel.locator(".equipment dd svg.unknown").count() == 1
        assert panel.locator(".equipment dd svg.yes").count() == 1
        assert panel.locator("li svg[aria-hidden=true]").count() == 4
        text = panel.inner_text()
        assert all(t in text for t in ("Geräteinformationen", "Kobra X", "20030", "1.2.3", "ACE 2 Pro",
                                       "Kameralicht", "Automatische Nivellierung", "Nicht angeschlossen", "Unbekannt"))
        assert panel.locator("li").count() == 4
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.evaluate("""display("en","online",{device_profile:{...profile,model:"Photon Mono M5s",
            online:true,technology:"resin",holder:null,slots:null,units:{},functions:["exposure_test"]},
            job_state:"printing",job_on_time:2.5,job_on_time_unit:"s",job_bottom_layers:0,job_off_time:0,resin_ml:25.5})""")
        assert panel.evaluate("el=>el.open")
        assert panel.locator("summary").evaluate("el=>el.matches(':focus')")
        assert card.locator("header svg.vat").count() == 1
        assert "Device information" in panel.inner_text() and "Exposure test" in panel.inner_text()
        assert "25.5 ml" in card.locator(".exposure").inner_text()
        assert "0 s" in card.locator(".exposure").inner_text()
        assert "2.5 s" in card.inner_text() and "Bottom layers" in card.inner_text() and "ACE" not in card.inner_text()
        page.evaluate('display("de","offline",{device_profile:profile})')
        assert "Kobra X" in panel.inner_text() and "Materialplätze" not in panel.inner_text()
        assert panel.locator(".equipment").count() == 0
        page.evaluate('display("de","online",{device_profile:{...profile,model:"Kobra S1 Max"}})')
        assert card.locator("header svg.enclosure").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        page.keyboard.press("Space")
        assert not panel.evaluate("el=>el.open")
        page.evaluate("""() => {
          window.streamCount = 0;
          window.loadCardHelpers = async () => ({createCardElement(config) {
            if (config.type !== "picture-entity" || config.camera_view !== "live" || config.entity !== "camera.test")
              throw Error("wrong camera");
            streamCount++;
            return document.createElement("test-stream");
          }});
          window.media = () => {
            const source = card.source;
            const attrs = source.states["sensor.test"].attributes;
            source.states["camera.test"] = {entity_id:"camera.test",state:"idle",attributes:{friendly_name:"Test"}};
            source.callWS = async msg => {
              if (msg.entity_id !== "sensor.test" || msg.type !== "anyprinthub/history") throw Error();
              return {jobs:[{name:"<img> test.gcode",result:"finished",minutes:91,amount:6,unit:"g",estimated:true,
                slicer:{layer_height:0.2,layer_count:10,fill_density:0,width:20,length:15,height:12}}],
                more:msg.page===1};
            };
            attrs.job_image_entity = "image.test";
            card.hass = source;
          };
          display("de","online",{device_profile:profile});
          media();
          card.setConfig({entity:"sensor.test",camera:"camera.test"});
        }""")
        modal = page.locator("dialog")
        assert page.evaluate("streamCount") == 0
        card.locator("button.model").click()
        assert modal.locator("svg.machine").count() == 1
        assert "Kobra X" in modal.inner_text()
        page.keyboard.press("Escape")
        card.locator("button.history").click()
        assert "1 h 31 min" in modal.inner_text() and "≈ 6 g" in modal.inner_text()
        modal.locator(".sliceInfo summary").click()
        assert "0,2 mm" in modal.inner_text() and "15 × 20 × 12 mm" in modal.inner_text()
        assert "Füllung · 0 %" in modal.inner_text()
        assert modal.locator("img").count() == 0
        modal.locator(".view button").click()
        assert modal.locator("li").count() == 2
        modal.locator("button.close").click()
        page.evaluate("""() => {
          card.source.callWS = async () => ({total:8,saved:0,sync:"ready",jobs:[],more:false});
        }""")
        card.locator("button.history").click()
        assert modal.locator(".counts dd").all_inner_texts() == ["8", "0"]
        assert "keine Einzelaufträge" in modal.inner_text()
        assert "automatisch gespeichert" in modal.inner_text()
        assert modal.evaluate("el=>el.scrollWidth<=el.clientWidth")
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          const preview = document.createElement('canvas').toDataURL().split(',')[1];
          card.source.callWS = async () => ({total:10,saved:1,sync:"offline",jobs:[
            {name:"Test",result:"failed",thumbnail:preview,minutes:120}],more:false});
        }""")
        card.locator("button.history").click()
        assert "Lokale Daten bleiben verfügbar" in modal.inner_text()
        assert "Fehlgeschlagen" in modal.inner_text()
        modal.locator("button.thumbnail").click()
        assert modal.locator(".enlarged img").count() == 1
        assert modal.evaluate("el=>el.scrollWidth<=el.clientWidth")
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          window.orders=[];
          const attrs=card.source.states["sensor.test"].attributes;
          attrs.mqtt_status="ready"; attrs.device_profile={...attrs.device_profile,functions:["file_manager"],usb:true};
          card.source.callWS=async m=>{
            if(m.type!=="anyprinthub/files") throw Error();
            orders.push(m);
            const item={key:"gear",name:"Planetengetriebe.gcode",size:3520896,date:1775000000};
            const slot=(slot,color)=>({slot,color,source:slot<4?"internal":"ace",material:"PLA"});
            if(m.action==="cloud") return {items:[item,{key:"cube",name:"Test.gcode",size:35,date:1770000000}],
              space:{used_bytes:160000000,total_bytes:500000000}};
            if(m.action==="directory") return {items:[],path:"/"};
            if(m.action==="preview") return {};
            if(m.action==="detail") return {...item,file_id:12,model:"Kobra X",mapped:true,seconds:5490,grams:26.3,
              dimensions:[58,58,27],material:"PLA",paints:[{material:"PLA",color:[25,178,180],grams:26.3}],
              checks:{nozzle:{current:0.4,expected:0.4,state:"match"},plate:{current:"low_temperature_plate",state:"unknown"}},
              suggestions:[5],slots:[slot(1,[25,178,180]),{...slot(2,[239,171,56]),material:"PETG",matches:["blocked"]},
                slot(4,[90,122,244]),{...slot(5,[215,87,120]),material:"PLA High Speed",matches:["variant"]}],
              options:["auto_leveling","flow_calibration","vibration_compensation","camera_timelapse"]};
            if(m.action==="review" && m.slots[0]===1) return {...item,model:"Kobra X",source:"cloud",slots:m.slots,
              options:m.options,estimate:{shortage:true,grams:26.3,rows:[{slot:1,material:"PLA",after:-5,grams:26.3,
                replacement:{name:"Lagune",slot:4,color:[90,122,244],remaining:90,same_color:false}}]}};
            if(m.action==="review") return {...item,model:"Kobra X",source:"cloud",ticket:"test",slots:m.slots,options:m.options};
            return {accepted:true};
          };
        }""")
        card.locator("button.files").click()
        modal.locator(".fileRow").first.wait_for()
        assert modal.locator(".fileRow").count() == 2
        modal.locator("select").select_option("size")
        modal.locator("input[type=search]").fill("getriebe")
        assert modal.locator(".fileRow").count() == 1
        modal.locator(".fileTabs button").last.click()
        assert page.evaluate("orders.every(m=>['cloud','preview'].includes(m.action))")
        modal.get_by_text("Ordner anfordern").click()
        modal.get_by_text("Keine Dateien", exact=True).wait_for()
        assert page.evaluate("orders.at(-1).confirmed && orders.at(-1).source==='usb'")
        modal.locator(".fileTabs button").first.click()
        modal.locator(".fileRow").first.click()
        modal.locator(".spoolChoice button").first.wait_for()
        assert "Cloud-Datei-ID 12" in modal.inner_text()
        leveling=modal.get_by_role("checkbox",name="Nivellierung",exact=True)
        assert leveling.is_checked()
        leveling.uncheck()
        assert modal.locator(".spoolChoice button").nth(1).is_disabled()
        assert modal.locator(".spoolChoice button").last.get_attribute("aria-pressed") == "true"
        assert "Druckvorprüfung" in modal.inner_text() and "Profil prüfen" in modal.inner_text()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        modal.locator(".variantNote input").check()
        assert not modal.locator("button.primary").is_disabled()
        modal.locator(".autoMap button").click()
        assert modal.locator("button.primary").is_disabled()
        assert modal.locator("button.primary").is_disabled()
        modal.locator(".spoolChoice button").first.click()
        modal.locator("button.primary").click()
        modal.locator(".replacement button").wait_for()
        assert page.evaluate("orders.at(-1).options.auto_leveling===false")
        assert "Lagune" in modal.inner_text() and "Farbabweichung prüfen" in modal.inner_text()
        assert "Druck jetzt starten" not in modal.inner_text()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        modal.locator(".replacement button").click()
        assert modal.locator(".spoolChoice button").nth(2).get_attribute("aria-pressed") == "true"
        assert not page.evaluate("orders.some(m=>m.action==='start')")
        assert not leveling.is_checked()
        leveling.check()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        modal.locator("button.primary").click()
        modal.get_by_text("Druck jetzt starten").wait_for()
        assert modal.locator("button.primary").is_disabled()
        assert page.evaluate("orders.at(-1).slots[0]===4 && orders.at(-1).options.auto_leveling")
        modal.locator("input").check()
        modal.locator("button.primary").click()
        assert page.evaluate("orders.filter(m=>m.action==='start' && m.confirmed && m.key==='test').length===1")
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          const original=card.source.callWS;
          card.source.fetchWithAuth=async(path,init)=>{
            if(path!=="/api/anyprinthub/transfer"||init.headers["X-Transfer"]!=="upload") throw Error();
            return {ok:true,json:async()=>({received:Number(init.headers["X-Offset"])+init.body.size})};
          };
          card.source.callWS=async m=>{
            if(m.action==="begin"||m.action==="inspect"){
              if(m.action==="begin")window.isPlate=m.name.endsWith(".3mf");
              orders.push(m);
              if(window.isPlate && m.action==="inspect") return {preview_only:true,name:"sample.3mf",
                ...(!m.plate?{plates:["plate_1.gcode","plate_2.gcode"]}:
                  {paths:btoa(String.fromCharCode(...new Uint8Array(new Float32Array([0,0,0,1,1,1]).buffer))),grams:25})};
              return {key:"upload",size:3520896,name:"Planetengetriebe.gcode",grams:26.3};
            }
            if(m.action==="delete_review"){
              orders.push(m);
              return {name:"Test.gcode",source:"cloud",ticket:"remove"};
            }
            if(m.action==="review"&&m.key==="upload"){
              orders.push(m);
              return {name:"Planetengetriebe.gcode",source:"upload",model:"Kobra X",ticket:"print",
                options:m.options,slots:m.slots,estimate:{grams:26.3,cost:0.526,rows:[{slot:1,color:[25,178,180],material:"PLA",grams:26.3,remaining:625,after:598.7,cost:0.526}]}};
            }
            return original(m);
          };
          orders.length=0;
        }""")
        card.locator("button.files").click()
        modal.locator(".fileDrop").wait_for()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        modal.locator("input[type=file]").set_input_files({
            "name":"sample.3mf","mimeType":"application/zip","buffer":b"synthetic"})
        modal.locator("select").select_option("2")
        modal.locator(".platePreview .pathView").wait_for()
        assert "25 g" in modal.inner_text() and not modal.locator("button.primary").count()
        assert page.evaluate("orders.at(-1).plate===2")
        modal.get_by_text("Zur Cloud",exact=True).click()
        modal.locator(".fileRow").last.click()
        modal.get_by_text("Datei löschen", exact=True).click()
        modal.locator("button.danger").wait_for()
        assert modal.locator("button.danger").is_disabled()
        modal.get_by_text("Abbrechen",exact=True).click()
        modal.locator("input[type=file]").set_input_files({
            "name":"demo.gcode","mimeType":"text/plain","buffer":b"G1 X3 E1"})
        modal.locator(".spoolChoice button").first.click()
        modal.locator("button.primary").click()
        modal.locator(".quote").wait_for()
        assert "Türkis" in modal.locator(".quote").inner_text() and "PLA" in modal.locator(".quote").inner_text()
        assert "0,53" in modal.inner_text() and "598,7" in modal.inner_text()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        assert modal.locator("button.primary").is_disabled()
        modal.get_by_text("Zurück",exact=True).click()
        modal.get_by_text("In Cloud speichern",exact=True).click()
        assert page.evaluate("orders.every(m=>!['save','start','delete'].includes(m.action))")
        modal.get_by_text("Jetzt hochladen",exact=True).click()
        modal.get_by_text("In der Cloud gespeichert").wait_for()
        assert page.evaluate("orders.at(-1).action==='save' && orders.at(-1).confirmed")
        page.keyboard.press("Escape")
        card.locator("button.files").click()
        modal.locator(".fileDrop").evaluate("""el=>{
          const dataTransfer=new DataTransfer();
          dataTransfer.items.add(new File(["G1 X1 E1"],"cube.gcode"));
          el.dispatchEvent(new DragEvent("drop",{dataTransfer,cancelable:true}));
        }""")
        modal.locator(".spoolChoice button").first.wait_for()
        page.keyboard.press("Escape")
        assert page.evaluate("orders.at(-1).action==='abort'")
        page.evaluate("""() => {
          window.rollCalls=[];
          const slots=[[27,194,182],[255,157,49],[241,230,212],[117,124,242],[230,79,119],[139,152,162]].map((color,i)=>({
            slot:i+1,source:i<3?"internal":"ace",color,material:i===2?"PETG":"PLA",roll:i===5?null:String(i+1)}));
          const rolls=slots.slice(0,5).map((s,i)=>({...s,id:s.roll,name:["Lagune","Mandarine","Creme","Lavendel","Himbeere"][i],
            remaining:[625,85,736,285,910][i],estimated:true,capacity:1000,threshold:100,price:20}));
          const stat=grams=>({grams,cost:grams*0.02,missing:0,estimated:true});
          card.source.callWS=async m=>{
            if(m.type!=="anyprinthub/spools") throw Error();
            rollCalls.push(m);
            return {slots,rolls,revision:"demo",stats:{day:stat(36),month:stat(350),all:stat(1075)}};
          };
        }""")
        card.locator("button.reel").click()
        modal.locator(".rollRow").first.wait_for()
        assert "Wenig Material" in modal.inner_text()
        assert modal.locator(".view").evaluate("el=>el.scrollWidth<=el.clientWidth")
        modal.locator(".rollRow").first.click()
        modal.get_by_text("Rolle bearbeiten").click()
        assert modal.locator("input[name=color]").input_value()=="#1bc2b6"
        modal.locator("input[name=manufacturer]").fill("Free brand")
        modal.locator("input[name=product]").fill("Rapid PLA+")
        modal.locator("input[name=code]").fill("001")
        modal.locator("input[name=color]").fill("#aabbcc")
        modal.locator("input[name=remaining]").fill("245.5")
        modal.get_by_text("Lokal speichern").click()
        modal.get_by_text("Lokal gespeichert").wait_for()
        assert page.evaluate("rollCalls.at(-1).remaining===245.5 && rollCalls.at(-1).confirmed")
        assert page.evaluate("""()=>{const r=rollCalls.at(-1);return r.manufacturer==='Free brand' &&
          r.product==='Rapid PLA+' && r.code==='001' && r.diameter===1.75 && r.tare===null &&
          r.material==='PLA' && r.color.join(',')==='170,187,204'}""")
        modal.locator(".rollRow").last.click()
        modal.get_by_text("Neue Rolle anlegen").click()
        modal.locator("input[name=capacity]").fill("750")
        assert modal.locator("input[name=remaining]").input_value()=="750"
        modal.get_by_text("Lokal speichern").click()
        modal.locator(".fileTabs button").last.click()
        assert "Dieser Monat" in modal.inner_text()
        assert page.evaluate("rollCalls.length===3 && rollCalls.at(-1).slot===6")
        modal.get_by_text("Lagerrolle anlegen").click()
        modal.locator("[name=material]").fill("PETG")
        modal.get_by_text("Lokal speichern").click()
        modal.get_by_text("Lokal gespeichert").wait_for()
        assert page.evaluate("rollCalls.at(-1).action==='stock' && !rollCalls.at(-1).slot && rollCalls.at(-1).material==='PETG'")
        page.keyboard.press("Escape")
        page.evaluate("""() => {
          card.source.callWS=async m=>{
            if(m.type!=="anyprinthub/spools" || m.action!=="list") throw Error();
            return {slots:[{slot:1,source:"internal",material:"PLA",color:[27,194,182],previous:"1"},
              {slot:2,source:"ace",material:"PLA",tagged:true,ambiguous:true}],
              rolls:[{name:"Lagune",material:"PLA",id:"1",color:[27,194,182],remaining:300,capacity:750,threshold:100}]};
          };
        }""")
        card.locator("button.reel").click()
        modal.locator(".rollRow").last.click()
        assert "mehreren Fächern" in modal.inner_text() and not modal.locator(".rollRow").count()
        modal.get_by_text("‹ Übersicht").click()
        modal.locator(".rollRow").first.click()
        assert "Bisher Lagune" in modal.inner_text()
        modal.locator(".rollRow").first.click()
        assert "Rolle zuordnen?" in modal.inner_text() and modal.get_by_role("button", name="Bestätigen").is_visible()
        page.keyboard.press("Escape")
        card.locator("button.live").click()
        assert modal.locator("test-stream").count() == 1
        modal.locator("button.expand").click()
        assert modal.evaluate("el=>el.clientWidth") == 320
        page.evaluate("""() => {
          card.hass = {...card.source,states:{...card.source.states,
            "sensor.test":{...card.source.states["sensor.test"]}}};
        }""")
        assert page.evaluate("streamCount") == 1 and modal.locator("test-stream").count() == 1
        page.keyboard.press("Escape")
        assert page.locator("test-stream").count() == 0
        assert card.locator("button.live").evaluate("el=>el.matches(':focus')")
        page.route("**/api/image_proxy/**", lambda route: route.abort())
        page.evaluate("""() => {
          display("de","online",{device_profile:profile,job_state:"printing",job_name:"Demo",job_image_entity:"image.test"});
          card.hass = {...card.source,states:{...card.source.states,"image.test":{state:"now",
            attributes:{entity_picture:"/api/image_proxy/image.test?demo"}}}};
          const btn = card.shadowRoot.querySelector("button.zoom");
          if (!btn) throw Error("missing preview");
          btn.click();
        }""")
        assert modal.locator("img").count() == 1
        page.evaluate('display("de","offline",{device_profile:profile})')
        assert page.locator("dialog,button.zoom").count() == 0
        page.evaluate("""() => {
          media();
          const editor = document.querySelector("anyprinthub-card-editor");
          editor.hass = card.source;
          editor.setConfig({entity:"sensor.test"});
          editor.addEventListener("config-changed", e=>window.selection=e.detail.config);
        }""")
        page.locator("select").last.select_option("camera.test")
        assert page.evaluate("selection.camera") == "camera.test"
        assert page.evaluate("document.documentElement.scrollWidth <= 320")
        for model in ("Kobra 2", "Kobra 2 Pro", "Kobra 2 Max", "Kobra 3", "Kobra 3 Combo",
                      "Kobra 3 Combo V2", "Kobra 3 Max", "Kobra S1", "Kobra S1 Max", "Kobra X",
                      "Photon Mono M5s", "Photon Mono M7 Pro"):
            page.evaluate("""model => display("de","online",{device_profile:{...profile,model,
              technology:model.startsWith("Photon")?"resin":"fdm"}})""", model)
            assert card.locator("button.model svg.machine").count() == 1
            assert page.evaluate("document.documentElement.scrollWidth <= 320")
        assert not errors, errors
        native_camera(browser, script)
        native_camera(browser, script, "http://example.test/")
        dashboard(browser)
        dashboard(browser, "http://example.test/")
        browser.close()
        print("Card render, updates, offline, editor, duplicate load and narrow viewport passed")


if __name__ == "__main__":
    main()
