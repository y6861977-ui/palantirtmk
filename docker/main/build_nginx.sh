#!/bin/bash

set -euxo pipefail

NGINX_VERSION="1.30.9"
# sha256 of the official https://nginx.org/download/nginx-${NGINX_VERSION}.tar.gz.
# Verified against the PGP signature (nginx-${NGINX_VERSION}.tar.gz.asc) signed by
# the nginx release key published at https://nginx.org/keys/arut.key
# (Roman Arutyunyan, 4338 7825 DDB1 BB97 EC36  BA5D 007C 8D7C 15D8 7369).
NGINX_SHA256="ac9d2bdee6da1f98e12eedf25775048dab2ca2253a4979f54f0402eaaf414039"
VOD_MODULE_VERSION="v1.11.3"
SET_MISC_MODULE_VERSION="v0.33"
NGX_DEVEL_KIT_VERSION="v0.3.3"
VOD_MODULE_PATCH="/deps/nginx-vod-module.patch"

# The unchanged archives, our patch and this script: the complete source of the
# nginx program, which the image offers for download.
SOURCE_DIR="/tmp/nginx-source"
mkdir -p "${SOURCE_DIR}" /sources
cp "${VOD_MODULE_PATCH}" "${BASH_SOURCE[0]}" "${SOURCE_DIR}/"

source /etc/os-release

if [[ "$VERSION_ID" == "12" ]]; then
    sed -i '/^Types:/s/deb/& deb-src/' /etc/apt/sources.list.d/debian.sources
else
    cp /etc/apt/sources.list /etc/apt/sources.list.d/sources-src.list
    sed -i 's|deb http|deb-src http|g' /etc/apt/sources.list.d/sources-src.list
fi

apt-get update
apt-get -yqq build-dep nginx

apt-get -yqq install --no-install-recommends ca-certificates wget
update-ca-certificates -f
apt install -y ccache

export PATH="/usr/lib/ccache:$PATH"

mkdir /tmp/nginx
wget -nv https://nginx.org/download/nginx-${NGINX_VERSION}.tar.gz
echo "${NGINX_SHA256}  nginx-${NGINX_VERSION}.tar.gz" | sha256sum -c -
tar -zxf nginx-${NGINX_VERSION}.tar.gz -C /tmp/nginx --strip-components=1
mv nginx-${NGINX_VERSION}.tar.gz "${SOURCE_DIR}/"
mkdir /tmp/nginx-vod-module
wget -nv https://github.com/dio-az/nginx-vod-module/archive/refs/tags/${VOD_MODULE_VERSION}.tar.gz
tar -zxf ${VOD_MODULE_VERSION}.tar.gz -C /tmp/nginx-vod-module --strip-components=1
mv ${VOD_MODULE_VERSION}.tar.gz "${SOURCE_DIR}/nginx-vod-module-${VOD_MODULE_VERSION}.tar.gz"
# Our changes to the module. They live in a file of their own because the AGPL
# obliges us to hand them to every user, see licenses/README.md.
patch -d /tmp/nginx-vod-module/ -p1 < "${VOD_MODULE_PATCH}"


mkdir /tmp/ngx_devel_kit
wget https://github.com/vision5/ngx_devel_kit/archive/refs/tags/${NGX_DEVEL_KIT_VERSION}.tar.gz
tar -zxf ${NGX_DEVEL_KIT_VERSION}.tar.gz -C /tmp/ngx_devel_kit --strip-components=1
mv ${NGX_DEVEL_KIT_VERSION}.tar.gz "${SOURCE_DIR}/ngx_devel_kit-${NGX_DEVEL_KIT_VERSION}.tar.gz"

mkdir /tmp/nginx-set-misc-module
wget https://github.com/openresty/set-misc-nginx-module/archive/refs/tags/${SET_MISC_MODULE_VERSION}.tar.gz
tar -zxf ${SET_MISC_MODULE_VERSION}.tar.gz -C /tmp/nginx-set-misc-module --strip-components=1
mv ${SET_MISC_MODULE_VERSION}.tar.gz "${SOURCE_DIR}/set-misc-nginx-module-${SET_MISC_MODULE_VERSION}.tar.gz"

tar -czf /sources/nginx-source.tar.gz -C /tmp nginx-source

cd /tmp/nginx

./configure --prefix=/usr/local/nginx \
    --with-file-aio \
    --with-http_sub_module \
    --with-http_ssl_module \
    --with-http_v2_module \
    --with-http_auth_request_module \
    --with-http_realip_module \
    --with-threads \
    --add-module=../ngx_devel_kit \
    --add-module=../nginx-set-misc-module \
    --add-module=../nginx-vod-module \
    --with-cc-opt="-O3 -Wno-error=implicit-fallthrough"

make CC="ccache gcc" -j$(nproc) && make install
rm -rf /usr/local/nginx/html /usr/local/nginx/conf/*.default
