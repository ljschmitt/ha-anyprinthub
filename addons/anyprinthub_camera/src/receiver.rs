//! Fixed-profile simulation of the encoded-frame callback, after decryption.
//! Only the two built-in, constant-rate fixtures are accepted.
use bytes::{BufMut, Bytes, BytesMut};

pub struct Fixture {
    pub init: &'static [u8],
    raw: &'static [u8],
    offsets: [usize; 31],
}

impl Fixture {
    pub fn frames(&self) -> impl Iterator<Item = &[u8]> {
        self.offsets
            .windows(2)
            .cycle()
            .map(|p| &self.raw[p[0]..p[1]])
    }
}

pub static KOBRA_3: Fixture = Fixture {
    init: include_bytes!(concat!(env!("OUT_DIR"), "/kobra3.init")),
    raw: include_bytes!(concat!(env!("OUT_DIR"), "/kobra3.h264")),
    offsets: include!(concat!(env!("OUT_DIR"), "/kobra3.rs")),
};
pub static KOBRA_X: Fixture = Fixture {
    init: include_bytes!(concat!(env!("OUT_DIR"), "/kobrax.init")),
    raw: include_bytes!(concat!(env!("OUT_DIR"), "/kobrax.h264")),
    offsets: include!(concat!(env!("OUT_DIR"), "/kobrax.rs")),
};

const FPS: usize = 15;
const TRUN: u32 = 24 + 4 * FPS as u32;
const TRAF: u32 = 8 + 24 + 20 + TRUN;
const MOOF: u32 = 8 + 16 + TRAF;

#[derive(Default)]
pub struct Receiver {
    sequence: u32,
    sizes: [u32; FPS],
    frames: usize,
    fragment: BytesMut,
}

impl Receiver {
    /// One Annex B access unit per callback. No decoder or frame history.
    pub fn encoded_frame(&mut self, frame: &[u8]) -> Option<Bytes> {
        if self.frames == 0 {
            self.fragment.reserve(96 * 1024);
            self.fragment.resize((MOOF + 8) as usize, 0);
        }
        let start = self.fragment.len();
        let mut key = false;
        let mut markers = frame
            .windows(3)
            .enumerate()
            .filter_map(|(i, w)| (w == b"\0\0\x01").then_some(i))
            .peekable();
        while let Some(i) = markers.next() {
            let mut end = markers.peek().copied().unwrap_or(frame.len());
            if end < frame.len() && frame[end - 1] == 0 {
                end -= 1;
            }
            let nal = &frame[i + 3..end];
            match nal[0] & 31 {
                7..=9 => continue, // SPS/PPS already in init, no delimiter needed
                5 => key = true,
                _ => {}
            }
            self.fragment.put_u32(nal.len() as u32);
            self.fragment.extend_from_slice(nal);
        }
        assert_eq!(key, self.frames == 0, "Invalid synthetic keyframe cadence");
        self.sizes[self.frames] = (self.fragment.len() - start) as u32;
        self.frames += 1;
        if self.frames < FPS {
            return None;
        }

        // ISO BMFF: one random-access group per fragment. Track 1, 15000 ticks/s,
        // 1000 ticks/sample, no B-frames. All integers are big-endian.
        let mdat = self.fragment.len() as u32 - MOOF;
        let time = u64::from(self.sequence) * 15000;
        self.sequence += 1;
        let mut header = &mut self.fragment[..(MOOF + 8) as usize];
        for value in [
            MOOF,
            code(b"moof"),
            16,
            code(b"mfhd"),
            0,
            self.sequence,
            TRAF,
            code(b"traf"),
            24,
            code(b"tfhd"),
            0x020028,
            1,
            1000,
            0x01010000,
            20,
            code(b"tfdt"),
            0x01000000,
            (time >> 32) as u32,
            time as u32,
            TRUN,
            code(b"trun"),
            0x000205,
            FPS as u32,
            MOOF + 8,
            0x02000000,
        ] {
            header.put_u32(value);
        }
        for size in self.sizes {
            header.put_u32(size);
        }
        header.put_u32(mdat);
        header.put_slice(b"mdat");
        self.frames = 0;
        Some(self.fragment.split().freeze())
    }
}

fn code(name: &[u8; 4]) -> u32 {
    u32::from_be_bytes(*name)
}

#[test]
fn independent_decodable_groups() {
    for fixture in [&KOBRA_3, &KOBRA_X] {
        let mut receiver = Receiver::default();
        for (i, frame) in fixture.frames().take(60).enumerate() {
            let output = receiver.encoded_frame(frame);
            assert_eq!(output.is_some(), i % FPS == FPS - 1);
            if let Some(data) = output {
                assert_eq!(&data[4..8], b"moof");
                assert_eq!(&data[MOOF as usize + 4..MOOF as usize + 8], b"mdat");
                assert_eq!(
                    data.len(),
                    (MOOF + 8 + receiver.sizes.iter().sum::<u32>()) as usize
                );
            }
        }
    }
}
