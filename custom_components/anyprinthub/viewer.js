// Imported only after the user starts a session. No camera or microphone capture.
export async function playReceiver(hass, ticket, video, signal) {
  // The relay supplies keyframe-aligned fragments in bursts. Start with a
  // small reserve and rebuild it after a real underrun, using the same POST.
  const reserve = 2;
  let filling = true;
  video.autoplay = false;
  video.addEventListener("waiting", () => {
    // play() can fire waiting before the decoder catches up with a full buffer.
    const ranges = video.buffered;
    for (let i=0;i<ranges.length;i++)
      if (ranges.start(i)<=video.currentTime && ranges.end(i)-video.currentTime>0.35) return;
    if (!video.seeking && !video.paused && video.readyState < 3) {
      filling = true;
      video.pause();
    }
  }, {signal});
  const source = new MediaSource();
  const url = URL.createObjectURL(source);
  const event = (target, name) => new Promise((resolve,reject) => {
    const cleanup = () => {
      target.removeEventListener(name,done);
      target.removeEventListener("error",failed);
      signal.removeEventListener("abort",failed);
    };
    const done = () => { cleanup(); resolve(); };
    const failed = () => { cleanup(); reject(Error()); };
    target.addEventListener(name,done);
    target.addEventListener("error",failed);
    signal.addEventListener("abort",failed);
    if (signal.aborted) failed();
  });
  signal.addEventListener("abort", () => {
    URL.revokeObjectURL(url);
    video.removeAttribute("src");
    video.load();
  }, {once:true});
  const opened = event(source,"sourceopen");
  video.src = url;
  await opened;
  signal.throwIfAborted();
  const response = await hass.fetchWithAuth("/api/anyprinthub/camera", {
    method:"POST", headers:{"X-Camera-Ticket":ticket}, signal, cache:"no-store", redirect:"error"
  });
  if (!response.ok || !response.body) throw Error();
  const reader = response.body.getReader();
  let buffer;
  let init = new Uint8Array();
  while (!signal.aborted) {
    const {value,done} = await reader.read();
    if (done || signal.aborted) return;
    let data = value;
    if (!buffer) {
      // FFmpeg writes avcC in the initialization segment. Read the actual
      // profile, constraints and level, including across HTTP chunk boundaries.
      if (init.length + value.length > 262144) throw Error();
      data = new Uint8Array(init.length + value.length);
      data.set(init);
      data.set(value,init.length);
      const start = Math.max(0,init.length-7);
      init = data;
      let i = start;
      for (; i+7<data.length; ++i) {
        if (data[i]===97 && data[i+1]===118 && data[i+2]===99 && data[i+3]===67 && data[i+4]===1) break;
      }
      if (i+7>=data.length) continue;
      const profile = Array.from(data.subarray(i+5,i+8),x=>x.toString(16).padStart(2,"0")).join("");
      buffer = source.addSourceBuffer('video/mp4; codecs="avc1.' + profile + '"');
      init = null;
    }
    buffer.appendBuffer(data);
    await event(buffer,"updateend");
    if (!buffer.buffered.length || signal.aborted) continue;
    const last = buffer.buffered.length - 1;
    const end = buffer.buffered.end(last);
    const start = buffer.buffered.start(last);
    if (end - video.currentTime > 6 || video.currentTime < start - 0.1)
      video.currentTime = Math.max(start, end - reserve - 0.4);
    const ahead = end - Math.max(start,video.currentTime);
    if (filling && ahead >= reserve - 0.01) {
      filling = false;
      // Do not block further HTTP reads while the browser waits for decoding.
      video.play().catch(error => {
        if (!signal.aborted && error.name !== "AbortError")
          video.dispatchEvent(new Event("error"));
      });
    }
    if (video.currentTime - buffer.buffered.start(0) > 10) {
      buffer.remove(0, video.currentTime - 5);
      await event(buffer,"updateend");
    }
  }
}

export async function prepareViewer(legacy) {
  if (typeof RTCPeerConnection !== "function") throw Error();
  if (!legacy) await import("./agora-4.24.4.js");
}

export async function connect(session, video, signal, fail, reconnecting, phase=()=>{}) {
  if (signal.aborted) return;
  if (session.transport === "kinesis") return kinesis(session, video, signal, fail, reconnecting);
  if (session.transport !== "agora") throw Error();
  const {default: sdk} = await import("./agora-4.24.4.js");
  if (signal.aborted) return;
  sdk.setLogLevel(4);
  sdk.disableLogUpload();
  const client = sdk.createClient({mode:"live", codec:"h264", role:"host"});
  let remote, publisher, pending, announced, joined=false, generation=0, retryTimer;
  const leave = () => { void client.leave().catch(() => {}); };
  signal.addEventListener("abort", () => {
    clearTimeout(retryTimer);
    client.removeAllListeners();
    remote?.stop();
    leave();
  }, {once:true});
  const matches = user => session.printer_uid == null || String(user.uid) === String(session.printer_uid);
  const publishing = user => publisher != null && String(user.uid) === publisher;
  async function subscribe(user, attempt=0) {
    if (signal.aborted || !joined || pending || remote || !publishing(user)) return;
    const request=++generation;
    pending=request;
    phase("subscribe");
    try {
      const track = await client.subscribe(user, "video");
      if (signal.aborted || request!==generation) { track.stop(); return; }
      const stream = track.getMediaStreamTrack();
      if(stream.readyState==="ended") throw Error();
      stream.addEventListener("ended", ()=>{
        if(request===generation) interrupted(user);
      }, {once:true,signal});
      phase("frames");
      video.srcObject = new MediaStream([stream]);
      remote = track;
    } catch {
      if(signal.aborted || request!==generation) return;
      // Retry the viewer subscription only. Never request another camera order.
      if(attempt>=2) { fail("subscribe"); return; }
      retryTimer=setTimeout(()=>{
        if(request===generation) void subscribe(user,attempt+1);
      },500*(attempt+1));
    } finally { if(pending===request) pending=null; }
  }
  function published(user, media) {
    if(signal.aborted || media!=="video" || !matches(user) || (publisher!=null && !publishing(user))) return;
    publisher=String(user.uid);
    announced=user;
    if(joined && !pending && !remote) {
      clearTimeout(retryTimer);
      void subscribe(user);
    }
  }
  function interrupted(user) {
    if(signal.aborted || !publishing(user)) return;
    ++generation;
    clearTimeout(retryTimer);
    pending=announced=null;
    remote?.stop();
    remote=null;
    video.srcObject=null;
    phase("publisher");
    reconnecting(true);
  }
  client.on("user-published", published);
  client.on("user-unpublished", (user, media) => {
    if (media === "video") interrupted(user);
  });
  client.on("user-left", user => { if (publishing(user)) fail("left"); });
  client.on("connection-state-change", state => {
    if (state === "DISCONNECTED") fail("disconnected");
    if (state === "RECONNECTING" || state === "CONNECTED") reconnecting(state === "RECONNECTING");
  });
  client.on("crypt-error", ()=>fail("session"));
  client.on("token-privilege-did-expire", ()=>fail("session"));
  client.setEncryptionConfig(session.encryption_mode.toLowerCase().replaceAll("_","-"),
    session.encryption_key, Uint8Array.from(atob(session.encryption_kdf_salt), x => x.charCodeAt(0)));
  await client.join(session.appid, session.channel, session.rtc_token, session.client_uid || null);
  if (signal.aborted) { leave(); return; }
  joined=true;
  phase("publisher");
  if(announced) published(announced,"video");
  for (const user of client.remoteUsers) if (user.hasVideo) published(user, "video");
}

function kinesis(session, video, signal, fail, reconnecting) {
  const peer = new RTCPeerConnection({iceServers:session.ice_servers});
  let socket, offered = false, queue = Promise.resolve();
  const local = [], remote = [];
  signal.addEventListener("abort", () => {
    socket?.close();
    peer.close();
  }, {once:true});
  socket = new WebSocket(session.signaling_url);
  const on = (target, type, listener) => target.addEventListener(type, listener, {signal});
  const send = (action, data) => {
    if (!signal.aborted) socket.send(JSON.stringify({action, messagePayload:btoa(JSON.stringify(data))}));
  };
  peer.addTransceiver("video", {direction:"recvonly"});
  on(peer,"track",({track}) => {
    if (track.kind !== "video") return;
    on(track,"ended",fail);
    video.srcObject = new MediaStream([track]);
  });
  on(peer,"connectionstatechange",() => {
    if (["failed","closed"].includes(peer.connectionState)) fail();
    else reconnecting(peer.connectionState === "disconnected");
  });
  on(peer,"icecandidate",({candidate}) => {
    if (!candidate) return;
    try {
      if (offered) send("ICE_CANDIDATE",candidate);
      else local.push(candidate);
    } catch { fail(); }
  });
  on(socket,"open",async () => {
    try {
      await peer.setLocalDescription(await peer.createOffer());
      send("SDP_OFFER",peer.localDescription);
      offered = true;
      for (const candidate of local.splice(0)) send("ICE_CANDIDATE",candidate);
    } catch { fail(); }
  });
  async function receive(data) {
    if (signal.aborted || typeof data !== "string") return;
    let message;
    try { message = JSON.parse(data); } catch { return; }
    if (message?.messageType === "STATUS_RESPONSE" && message.statusResponse?.statusCode >= 400) {
      fail(); return;
    }
    if (!message?.messagePayload) return;
    const decode = () => JSON.parse(atob(message.messagePayload));
    if (message.messageType === "SDP_ANSWER") {
      const description = decode();
      if (description.type !== "answer") throw Error();
      await peer.setRemoteDescription(description);
      for (const ice of remote.splice(0)) await peer.addIceCandidate(ice);
    } else if (message.messageType === "ICE_CANDIDATE") {
      if (peer.remoteDescription) await peer.addIceCandidate(decode());
      else if (remote.length < 128) remote.push(decode());
    }
  }
  on(socket,"message",event => { queue = queue.then(() => receive(event.data)).catch(fail); });
  on(socket,"error",fail);
  on(socket,"close",fail);
}
