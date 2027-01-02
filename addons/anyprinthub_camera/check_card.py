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
              return new Response(new ReadableStream({start(controller){
                for(let i=0;i<sample.length;i+=16000) controller.enqueue(sample.slice(i,i+16000));
                options.signal.addEventListener("abort",()=>controller.close());
              }}));
            }
          };
        }""")
        assert not page.evaluate("window.isSecureContext")
        page.locator("button.camera").click()
        assert page.evaluate("!probes && !calls.length")
        page.locator("dialog button.play").click()
        page.locator("dialog [data-state=live]").wait_for(timeout=8000)
        video = page.locator("dialog video")
        assert video.evaluate("v=>[v.videoWidth,v.videoHeight]") == [640, 360]
        assert page.evaluate("probes === 1 && calls.length === 1 && !videoSignal.aborted")
        page.locator("dialog button.close").click()
        assert page.evaluate("videoSignal.aborted")
        assert not errors, errors
        print("HTTP card decoded the container output and cancelled on close")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
