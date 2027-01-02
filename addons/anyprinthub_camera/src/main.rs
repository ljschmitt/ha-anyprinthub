//! Simulation only. No upstream network client, printer API or account data.
use bytes::Bytes;
use http_body_util::{combinators::UnsyncBoxBody, BodyExt, Full, StreamBody};
use hyper::{
    body::{Frame, Incoming},
    server::conn::http1,
    service::service_fn,
    Method, Request, Response,
};
use hyper_util::rt::{TokioIo, TokioTimer};
use std::{
    convert::Infallible,
    env, io,
    net::Ipv4Addr,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::Duration,
};
use tokio::{
    net::TcpListener,
    sync::{watch, Notify, Semaphore},
    time,
};
use tokio_stream::{wrappers::WatchStream, StreamExt};

mod receiver;
use receiver::{Fixture, Receiver, KOBRA_3, KOBRA_X};
const MAX_VIEWERS: usize = 4;
const SUPERVISOR: Ipv4Addr = Ipv4Addr::new(172, 30, 32, 2);
type Body = UnsyncBoxBody<Bytes, Infallible>;

struct Camera {
    fixture: &'static Fixture,
    latest: watch::Sender<Bytes>,
    start: Notify,
    fragments: AtomicU64,
}

impl Camera {
    async fn run(&self) {
        loop {
            self.start.notified().await;
            let mut tick = time::interval(Duration::from_secs_f64(1.0 / 15.0));
            tick.set_missed_tick_behavior(time::MissedTickBehavior::Skip);
            let mut frames = self.fixture.frames();
            let mut receiver = Receiver::default();
            loop {
                tokio::select! {
                    biased;
                    _ = self.latest.closed() => break,
                    _ = tick.tick() => {
                        if let Some(chunk) = receiver.encoded_frame(frames.next().unwrap()) {
                            if self.latest.send(chunk).is_err() { break; }
                            self.fragments.fetch_add(1, Ordering::Relaxed);
                        }
                    }
                }
            }
            self.latest.send_replace(Bytes::new());
        }
    }

    fn stream(&self, progress: Arc<Notify>) -> Body {
        let receiver = self.latest.subscribe();
        if self.latest.receiver_count() == 1 {
            self.start.notify_one();
        }
        let init = Bytes::from_static(self.fixture.init);
        let chunks = tokio_stream::once(init)
            .chain(WatchStream::from_changes(receiver))
            .map(move |bytes| {
                progress.notify_one();
                Ok::<_, Infallible>(Frame::data(bytes))
            });
        StreamBody::new(chunks).boxed_unsync()
    }

    fn state(&self) -> String {
        let viewers = self.latest.receiver_count();
        let count = self.fragments.load(Ordering::Relaxed);
        format!(r#"{{"viewers":{viewers},"fragments":{count}}}"#)
    }
}

struct Addon {
    kobra3: Camera,
    kobrax: Camera,
}

impl Addon {
    async fn handle(
        &self,
        req: Request<Incoming>,
        progress: Arc<Notify>,
    ) -> Result<Response<Body>, Infallible> {
        let plain = |data: Bytes| Full::new(data).boxed_unsync();
        let viewers = self.kobra3.latest.receiver_count() + self.kobrax.latest.receiver_count();
        let (status, mime, body) = match (req.method(), req.uri().path()) {
            (&Method::GET, "/") => (
                200,
                "text/html; charset=utf-8",
                plain(Bytes::from_static(include_bytes!("index.html"))),
            ),
            (&Method::GET, "/status") => {
                let data = format!(
                    r#"{{"simulation":true,"kobra3":{},"kobrax":{}}}"#,
                    self.kobra3.state(),
                    self.kobrax.state()
                );
                (200, "application/json", plain(data.into()))
            }
            (&Method::GET, "/stream/kobra3" | "/stream/kobrax") if viewers >= MAX_VIEWERS => {
                (429, "text/plain", plain("Busy".into()))
            }
            (&Method::GET, "/stream/kobra3") => (200, "video/mp4", self.kobra3.stream(progress)),
            (&Method::GET, "/stream/kobrax") => (200, "video/mp4", self.kobrax.stream(progress)),
            (&Method::GET, _) => (404, "text/plain", plain("Not found".into())),
            _ => (405, "text/plain", plain("GET only".into())),
        };
        Ok(Response::builder()
            .status(status)
            .header("Content-Type", mime)
            .header("Cache-Control", "no-store")
            .header("X-Content-Type-Options", "nosniff")
            .header("Cross-Origin-Resource-Policy", "same-origin")
            .body(body)
            .unwrap())
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> io::Result<()> {
    let (host, port, allowed) = match env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [] => (Ipv4Addr::LOCALHOST, 0, Ipv4Addr::LOCALHOST),
        [arg] if arg == "--ingress" => (Ipv4Addr::UNSPECIFIED, 8099, SUPERVISOR),
        _ => return Err(io::Error::other("Usage: anyprinthub-camera [--ingress]")),
    };
    let listener = TcpListener::bind((host, port)).await?;
    if port == 0 {
        println!("http://{}/", listener.local_addr()?);
    }
    let camera = |fixture| Camera {
        fixture,
        latest: watch::Sender::new(Bytes::new()),
        start: Notify::new(),
        fragments: Default::default(),
    };
    let addon = Arc::new(Addon {
        kobra3: camera(&KOBRA_3),
        kobrax: camera(&KOBRA_X),
    });
    let source = addon.clone();
    tokio::spawn(async move {
        tokio::join!(source.kobra3.run(), source.kobrax.run());
    });
    let slots = Arc::new(Semaphore::new(12));
    loop {
        let (socket, peer) = listener.accept().await?;
        if peer.ip() != allowed {
            continue;
        }
        let Ok(slot) = slots.clone().try_acquire_owned() else {
            continue;
        };
        let camera = addon.clone();
        tokio::spawn(async move {
            let _slot = slot;
            let progress = Arc::new(Notify::new());
            let connection = http1::Builder::new()
                .timer(TokioTimer::new())
                .header_read_timeout(Duration::from_secs(5))
                .keep_alive(false)
                .serve_connection(
                    TokioIo::new(socket),
                    service_fn(|req| camera.handle(req, progress.clone())),
                );
            // Once the TCP and HTTP buffers fill, a stalled reader no longer
            // polls the body. Release its slot even if the socket stays open.
            let stalled = async {
                while time::timeout(Duration::from_secs(10), progress.notified())
                    .await
                    .is_ok()
                {}
            };
            tokio::select! {
                _ = connection => (),
                _ = stalled => (),
            }
        });
    }
}
