FROM debian:bookworm-slim AS sdk
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl g++ unzip
WORKDIR /build
COPY fetch-sdk.sh .
RUN sh fetch-sdk.sh && cd /native && sha256sum *.so > /sdk.sha256
COPY worker.cpp .
RUN g++ -std=c++17 -Os -Wall -Wextra -pthread -s -Iagora_sdk/include/c/base \
    -Iagora_sdk/include/c/api2 worker.cpp -Lagora_sdk -Wl,-rpath-link,agora_sdk \
    -lagora_rtc_sdk -o /native/receiver

FROM --platform=$BUILDPLATFORM debian:bookworm-slim AS mux
ARG TARGETARCH
RUN sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends build-essential \
       $(if [ "$(dpkg --print-architecture)" != "$TARGETARCH" ]; then echo gcc-aarch64-linux-gnu; fi) \
    && mkdir /src && cd /src && apt-get source ffmpeg && tar czf /ffmpeg-source.tgz ffmpeg-*/
WORKDIR /src
RUN set -eu; cd ffmpeg-*/; cross=""; \
    if [ "$(dpkg --print-architecture)" != "$TARGETARCH" ]; then \
      test "$TARGETARCH" = arm64; apt-get install -y --no-install-recommends libc6-dev-arm64-cross; \
      cross="--enable-cross-compile --target-os=linux --arch=aarch64 --cross-prefix=aarch64-linux-gnu-"; fi; \
    ./configure $cross --disable-autodetect --disable-doc --disable-debug --disable-x86asm \
      --disable-everything --disable-network --disable-ffprobe --disable-ffplay --enable-small \
      --enable-protocol=pipe --enable-demuxer=h264 --enable-parser=h264 --enable-decoder=h264 \
      --enable-bsf=extract_extradata --enable-muxer=mp4 && make -j3 ffmpeg && cp ffmpeg /ffmpeg

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3-aiohttp ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*
COPY --from=mux /ffmpeg /usr/bin/ffmpeg
COPY --from=mux /ffmpeg-source.tgz /usr/share/doc/ffmpeg/
COPY --from=sdk /native/receiver /sdk.sha256 /opt/camera/
COPY gateway.py bootstrap.py fetch-sdk.sh /opt/camera/
WORKDIR /dev/shm
ENV HOME=/dev/shm
ENTRYPOINT ["/usr/bin/python3", "-IB", "/opt/camera/bootstrap.py"]
