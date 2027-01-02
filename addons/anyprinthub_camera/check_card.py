"""Exercise the actual HTTP card against an MP4 produced by check_container.py."""
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright


def main(media):
    base = Path(__file__).resolve().parents[2] / "custom_components" / "anyprinthub"
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": 320, "height": 700})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda route: route.abort())
        page.route("http://camera.test/", lambda r: r.fulfill(body="<body></body>", content_type="text/html"))
        page.route("**/viewer.js", lambda r: r.fulfill(path=base/"viewer.js", content_type="text/javascript"))
        page.route("**/sample.mp4", lambda r: r.fulfill(path=media, content_type="video/mp4"))
        page.goto("http://camera.test/")
        page.add_script_tag(type="module", content=(base/"anyprinthub-card.js").read_text(encoding="utf-8"))
        page.wait_for_function("() => !!customElements.get('anyprinthub-card')")
        page.evaluate("""async () => {
          const sample = new Uint8Array(await (await fetch("/sample.mp4")).arrayBuffer());
          const card = document.createElement('anyprinthub-card');
          document.body.append(card);
          card.setConfig({entity:"sensor.test"});
          window.calls = [];
          window.probes = 0;
          card.hass = {language:"de", user:{is_admin:true}, states:{"sensor.test":{
            entity_id:"sensor.test", state:"online", attributes:{anyprinthub:true,
            device_profile:{model:"Kobra X",technology:"fdm",online:true},
            native_camera:{revision:"one",legacy:false}}}},
            callWS:async msg=>{
              calls.push(msg);
              if (!msg.receiver || !msg.confirmed || msg.legacy) throw Error();
              return {transport:"receiver",ticket:"test"};
            },
            fetchWithAuth:async (path,options)=>{
              if(path!=="/api/anyprinthub/camera")throw Error();
              if(!options.method) { window.probes++; return Response.json({state:"ready"}); }
              if(options.method!=="POST" || options.headers["X-Camera-Ticket"]!=="test") throw Error();
              window.videoSignal=options.signal;
              window.messages=[];
              const status=card.shadowRoot.querySelector(".cameraControls p");
              new MutationObserver(()=>messages.push(status.innerText)).observe(status,{subtree:true,childList:true});
              return new Response(new ReadableStream({start(controller){
                const frames=[];
                for(let i=4;i<sample.length-4;++i)
                  if (String.fromCharCode(...sample.slice(i,i+4))==="moof") frames.push(i-4);
                if(frames.length!==6) throw Error();
                frames.push(sample.length);
                window.feed=i=>{
                  const end=frames[i+1];
                  for(let j=i?frames[i]:0;j<end;j+=16000)
                    controller.enqueue(sample.slice(j,Math.min(end,j+16000)));
                };
                window.closeStream=()=>controller.close();
                window.feed(0);
                options.signal.addEventListener("abort",()=>{if(controller.desiredSize!==0)controller.close();});
              }}));
            }
          };
        }""")
        assert not page.evaluate("window.isSecureContext")
        page.locator("button.camera").click()
        assert page.evaluate("!probes && !calls.length")
        page.locator("dialog button.play").click()
        page.wait_for_function("() => !!window.feed")
        page.wait_for_timeout(350)
        assert page.locator("dialog [data-state=live]").count() == 0
        page.evaluate("feed(1)")
        page.locator("dialog [data-state=live]").wait_for(timeout=8000)
        video = page.locator("dialog video")
        assert video.evaluate("v=>[v.videoWidth,v.videoHeight]") == [640, 360]
        for index in (2, 3):
            page.wait_for_timeout(1180)
            page.evaluate("i=>feed(i)", index)
            assert page.locator("dialog [data-state=live]").is_visible()
        assert video.evaluate("v=>v.currentTime>1.5")
        assert page.evaluate("!messages.some(t=>/wiederhergestellt|gepuffert/.test(t))")
        page.locator("dialog [data-state=buffering]").wait_for(timeout=6500)
        assert "Video wird gepuffert" in page.locator("dialog").inner_text()
        page.evaluate("feed(4);feed(5)")
        page.locator("dialog [data-state=live]").wait_for(timeout=4000)
        assert page.evaluate("probes === 1 && calls.length === 1 && !videoSignal.aborted")
        page.evaluate("closeStream()")
        page.get_by_text("Verbindung zum Videokanal verloren.",exact=True).wait_for(timeout=3500)
        assert page.evaluate("videoSignal.aborted && calls.length===1")
        page.locator("dialog button.play").click()
        page.wait_for_function("() => calls.length===2 && !videoSignal.aborted")
        page.locator("dialog button.close").click()
        assert page.evaluate("videoSignal.aborted")
        assert not errors, errors
        print("HTTP playback, jitter, buffering, recovery, disconnect and manual close passed")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
