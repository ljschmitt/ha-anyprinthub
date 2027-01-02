#!/bin/sh
set -eu
# Native packages selected by Agora Python Server SDK 2.4.12. No setup.py hooks.
case "$(dpkg --print-architecture)" in
  arm64)
    archive=agora_rtc_sdk_aarch64-linux-gnu-v4.4.33.5_1439632_SERVER_20261218_160217-1439632.zip
    digest=b6ad519e3d77ce6d33321285fdd4e3d0d9be99993d724d376cfd3088fa6d7d5e ;;
  amd64)
    archive=agora_rtc_sdk.v4.4.33.5_29326_SERVER_20261221_1056_ubuntu14_04_5_1443890_external-20260824_1848-3a.zip
    digest=fcced3d933145f97cf3d94ecbfe9a7569b8bb34622c32b4cf01450271fdd5af1 ;;
  *) exit 1 ;;
esac
curl -fsSL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 12 --max-time 120 --max-filesize 50000000 "https://download.agora.io/sdk/release/$archive" -o sdk.zip
echo "$digest  sdk.zip" | sha256sum -c -
unzip -q sdk.zip
dest=${1:-/native}
mkdir "$dest"
cd agora_sdk
cp libagora_rtc_sdk.so libagora-fdkaac.so libaosl.so "$dest/"
if [ "$(dpkg --print-architecture)" = amd64 ]; then
    cp libagora-ffmpeg.so libagora-soundtouch.so "$dest/"
fi
