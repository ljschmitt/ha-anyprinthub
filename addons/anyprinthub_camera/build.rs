//! Generate encoded test frames and matching AVC initialization data offline.
use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    for (model, pattern) in [
        ("kobra3", "testsrc2=size=640x360:rate=15"),
        ("kobrax", "testsrc2=size=640x360:rate=15,hflip"),
    ] {
        let run = |args: &str| {
            let result = Command::new("ffmpeg")
                .current_dir(&out)
                .args(["-nostdin", "-v", "error", "-y"])
                .args(args.split_whitespace())
                .output()
                .expect("ffmpeg with libx264 required at build time");
            assert!(
                result.status.success(),
                "{}",
                String::from_utf8_lossy(&result.stderr)
            );
            result.stdout
        };
        run(&format!(
            "-f lavfi -i {pattern} -t 2 -an -c:v libx264 -threads 2
            -profile:v baseline -level 3.0 -preset veryfast -b:v 600k -g 15
            -sc_threshold 0 -x264-params aud=1:repeat-headers=1 -f h264 {model}.h264"
        ));
        let raw = fs::read(out.join(format!("{model}.h264"))).unwrap();
        let mut offsets: Vec<_> = raw
            .windows(5)
            .enumerate()
            .filter_map(|(i, bytes)| (bytes == b"\0\0\0\x01\x09").then_some(i))
            .collect();
        assert_eq!(offsets.len(), 30);
        offsets.push(raw.len());
        fs::write(out.join(format!("{model}.rs")), format!("{offsets:?}")).unwrap();

        // FFmpeg derives the init segment from this fixture's SPS/PPS. The media
        // fragments themselves are assembled by the receiver during measurement.
        let mp4 = run(&format!(
            "-r 15 -f h264 -i {model}.h264 -c:v copy
            -video_track_timescale 15000 -movflags +empty_moov+default_base_moof+frag_keyframe
            -f mp4 pipe:1"
        ));
        let end = mp4.windows(4).position(|w| w == b"moof").unwrap() - 4;
        assert!(mp4[..end].windows(8).any(|w| w == b"avcC\x01\x42\xc0\x1e"));
        fs::write(out.join(format!("{model}.init")), &mp4[..end]).unwrap();
    }
}
