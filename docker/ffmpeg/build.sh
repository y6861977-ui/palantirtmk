#!/bin/bash
# Build our own ffmpeg and ffprobe together with their complete source.
#
# Not part of the image build yet, see docs/product/ffmpeg-build.md. It runs in the
# system of the product image, because libva, libdrm and OpenSSL come from there:
#
#   docker run --rm -v "$PWD/docker/ffmpeg:/build:ro" -v OUTPUT:/out debian:12 \
#       bash -c 'apt-get update && bash /build/build.sh packages /out &&
#                bash /build/build.sh gpl /out'
#
# Usage: build.sh packages|gpl|lgpl OUTPUT [DOWNLOADS]
#   packages  install what the build needs from Debian
#   gpl       with libx264, what the program uses today
#   lgpl      without GPL parts; the program needs changes before it can use it
#
# OUTPUT/bin gets the programs and OUTPUT/source everything they were built from.

set -euo pipefail

FFMPEG_VERSION="8.1.4"
X264_COMMIT="0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee"
OPUS_VERSION="1.6.1"
WEBP_VERSION="1.6.0"
LIBVPL_VERSION="2.17.0"
NV_CODEC_VERSION="13.0.19.1"
AMF_VERSION="1.5.3"

# file name, sha256, address
# ffmpeg: checked against the signature of the FFmpeg release key
#   (FCF9 86EA 15E6 E293 A564  4F10 B432 2F04 D676 58D8)
# x264: the same commit as in the FFmpeg 8.1 we ship today
SOURCES=(
    "ffmpeg-${FFMPEG_VERSION}.tar.xz 8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz"
    "x264-${X264_COMMIT}.tar.bz2 f05c59f2e83d494c36307025dca2d3afc6b4d185f3a3453d06cc4fecd7094057 https://code.videolan.org/videolan/x264/-/archive/${X264_COMMIT}/x264-${X264_COMMIT}.tar.bz2"
    "opus-${OPUS_VERSION}.tar.gz 6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1 https://ftp.osuosl.org/pub/xiph/releases/opus/opus-${OPUS_VERSION}.tar.gz"
    "libwebp-${WEBP_VERSION}.tar.gz 93a852c2b3efafee3723efd4636de855b46f9fe1efddd607e1f42f60fc8f2136 https://github.com/webmproject/libwebp/archive/refs/tags/v${WEBP_VERSION}.tar.gz"
    "libvpl-${LIBVPL_VERSION}.tar.gz 4de3e2faf1e8307fb282e4a43f443191810f6a6b0a484fffa7995ba1c814c6ec https://github.com/intel/libvpl/archive/refs/tags/v${LIBVPL_VERSION}.tar.gz"
    "nv-codec-headers-${NV_CODEC_VERSION}.tar.gz c293161bd92dac53f2f8fab08abcd4f96773c3644a57b23c2260b4be2311ab2f https://github.com/FFmpeg/nv-codec-headers/archive/refs/tags/n${NV_CODEC_VERSION}.tar.gz"
    "amf-headers-${AMF_VERSION}.tar.gz 0f521ad98041f8001147cded4a660127f18b1c27a801a5cd691bda1fa48381be https://github.com/GPUOpen-LibrariesAndSDKs/AMF/releases/download/v${AMF_VERSION}/AMF-headers-v${AMF_VERSION}.tar.gz"
)

PACKAGES=(
    bzip2 ca-certificates clang cmake curl g++ gcc libdrm-dev libssl-dev libva-dev
    make nasm pkg-config xz-utils zlib1g-dev
)

mode="${1:?usage: build.sh packages|gpl|lgpl OUTPUT [DOWNLOADS]}"
script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
output="$(mkdir -p "${2:?}" && cd "$2" && pwd)"

if [[ "${mode}" == packages ]]; then
    # a container that is thrown away does not need every file flushed to disk
    apt-get install -y -o Dpkg::Options::=--force-unsafe-io --no-install-recommends "${PACKAGES[@]}"
    exit
fi

case "${mode}" in
    gpl) license_options=(--enable-gpl --enable-libx264) ;;
    lgpl) license_options=() ;;
    *) echo "unknown mode: ${mode}" >&2; exit 2 ;;
esac

downloads="$(mkdir -p "${3:-${output}/source}" && cd "${3:-${output}/source}" && pwd)"
work="${BUILD_DIR:-/tmp/ffmpeg-build}"
prefix="${work}/prefix"
jobs="${JOBS:-2}"
rm -rf "${work}"
mkdir -p "${prefix}" "${output}/bin" "${output}/source"
export PKG_CONFIG_PATH="${prefix}/lib/pkgconfig${PKG_CONFIG_PATH:+:${PKG_CONFIG_PATH}}"

for entry in "${SOURCES[@]}"; do
    read -r name checksum url <<< "${entry}"
    if [[ "${mode}" == lgpl && "${name}" == x264-* ]]; then
        continue
    fi
    if [[ ! -f "${downloads}/${name}" ]]; then
        curl -fsSL --retry 3 -o "${downloads}/${name}.part" "${url}"
        mv "${downloads}/${name}.part" "${downloads}/${name}"
    fi
    echo "${checksum}  ${downloads}/${name}" | sha256sum -c -
    if [[ "${downloads}" != "${output}/source" ]]; then
        cp "${downloads}/${name}" "${output}/source/"
    fi
    part="${name%.tar.*}"
    # the version is not part of the folder name, so the steps below stay short
    folder="${work}/$(sed -E 's/-([0-9.]+|[0-9a-f]{40})$//' <<< "${part}")"
    mkdir -p "${folder}"
    tar -xf "${downloads}/${name}" -C "${folder}" --strip-components=1
done

cmake_library() {
    cmake -S "$1" -B "$1/out" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
        -DCMAKE_INSTALL_PREFIX="${prefix}" -DCMAKE_INSTALL_LIBDIR=lib \
        -DCMAKE_POSITION_INDEPENDENT_CODE=ON "${@:2}"
    cmake --build "$1/out" --parallel "${jobs}"
    cmake --install "$1/out"
}

if [[ "${mode}" == gpl ]]; then
    cd "${work}/x264"
    ./configure --prefix="${prefix}" --enable-static --enable-pic --disable-cli
    make -j"${jobs}"
    make install
fi

cd "${work}/opus"
./configure --prefix="${prefix}" --disable-shared --enable-static --with-pic \
    --disable-doc --disable-extra-programs
make -j"${jobs}"
make install

cmake_library "${work}/libwebp" -DWEBP_BUILD_ANIM_UTILS=OFF -DWEBP_BUILD_CWEBP=OFF \
    -DWEBP_BUILD_DWEBP=OFF -DWEBP_BUILD_GIF2WEBP=OFF -DWEBP_BUILD_IMG2WEBP=OFF \
    -DWEBP_BUILD_VWEBP=OFF -DWEBP_BUILD_WEBPINFO=OFF -DWEBP_BUILD_WEBPMUX=OFF \
    -DWEBP_BUILD_EXTRAS=OFF
cmake_library "${work}/libvpl" -DBUILD_TOOLS=OFF -DBUILD_EXAMPLES=OFF \
    -DBUILD_TESTS=OFF -DINSTALL_EXAMPLES=OFF

make -C "${work}/nv-codec-headers" PREFIX="${prefix}" install
mkdir -p "${prefix}/include"
cp -R "${work}/amf-headers/AMF" "${prefix}/include/"

# FFmpeg's own decoders, demuxers and parsers stay on: cameras differ. Everything
# from outside is off unless the program calls it, docs/product/ffmpeg-build.md.
options=(
    --prefix="${work}/install"
    --pkg-config-flags=--static
    --extra-cflags="-I${prefix}/include"
    --extra-ldflags="-L${prefix}/lib"
    # libvpl is written in C++, which a static library does not say
    --extra-libs="-lstdc++ -lpthread -lm"
    --disable-autodetect
    --disable-debug
    --disable-doc
    --disable-ffplay
    --enable-version3
    "${license_options[@]}"
    --enable-zlib
    --enable-openssl
    --enable-libopus
    --enable-libwebp
    --enable-libdrm
    --enable-vaapi
    --enable-libvpl
    --enable-ffnvcodec
    --enable-nvdec
    --enable-nvenc
    --enable-cuvid
    --enable-cuda-llvm
    --enable-amf
)
cd "${work}/ffmpeg"
./configure "${options[@]}" || { tail -n 30 ffbuild/config.log >&2; exit 1; }
make -j"${jobs}"
make install

install -s -m 755 "${work}/install/bin/ffmpeg" "${work}/install/bin/ffprobe" "${output}/bin/"
cp "${script}" "${output}/source/"
# the Debian packages that are linked in, with the version of their source
dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' \
    gcc-12 libc6-dev libdrm-dev libssl-dev libva-dev zlib1g-dev \
    > "${output}/source/debian-packages.txt" 2> /dev/null || true
"${output}/bin/ffmpeg" -hide_banner -version
