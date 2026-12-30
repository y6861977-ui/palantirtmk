#!/usr/bin/env bash
# Runs inside a clean container of one target system (see build-kit.sh).
# Downloads the official Docker packages and every package they need, and
# writes them to stdout as a tar archive with an apt index.
#
# Trust: the Docker repository key is checked against the fingerprint from
# docs.docker.com, and apt checks the signature and SHA256 of every package.
set -euo pipefail
exec 3>&1 1>&2

DOCKER_KEY=9DC858229FC7DD38854AE2D88D81803C0EBFCD88
export DEBIAN_FRONTEND=noninteractive
# shellcheck disable=SC1091
. /etc/os-release

# the package list of the untouched base system: helpers installed below must
# not hide packages that a server may lack
cp /var/lib/dpkg/status /tmp/status

# a short break of the network must not spoil the kit
echo "Acquire::Retries \"8\";" > /etc/apt/apt.conf.d/80retries
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl gnupg apt-utils >/dev/null

curl -fsSL --retry 8 --retry-all-errors "https://download.docker.com/linux/$ID/gpg" -o /tmp/docker.asc
keys=$(gpg --show-keys --with-colons /tmp/docker.asc 2>/dev/null)
[ "$(grep -c '^pub:' <<<"$keys")" = 1 ] && [ "$(awk -F: '/^fpr:/{print $10; exit}' <<<"$keys")" = "$DOCKER_KEY" ] \
  || { echo "the Docker repository key is not the expected one"; exit 1; }
chmod 644 /tmp/docker.asc
echo "deb [arch=amd64 signed-by=/tmp/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -qq

pick() { # pick <package> <version>: the full package version, exactly one build
  local v
  v=$(apt-cache madison "$1" | awk -F'|' '{gsub(/ /, "", $2); print $2}' \
    | awk -v v="$2" '{ s=$0; sub(/^[0-9]+:/, "", s); if (index(s, v "-") == 1) { print; exit } }')
  [ -n "$v" ] || { echo "$1 $2 is not published for $ID $VERSION_ID"; exit 1; }
  echo "$1=$v"
}
docker_ce=$(pick docker-ce "$DOCKER_VERSION")
docker_cli=$(pick docker-ce-cli "$DOCKER_VERSION")
containerd=$(pick containerd.io "$CONTAINERD_VERSION")
compose=$(pick docker-compose-plugin "$COMPOSE_VERSION")

mkdir -p /out /tmp/debs/partial
want=("$docker_ce" "$docker_cli" "$containerd" "$compose" apparmor e2fsprogs iproute2 tzdata)
opts=(-o Dir::State::status=/tmp/status -o Dir::Cache::archives=/tmp/debs --no-install-recommends --reinstall -y)
apt-get install "${opts[@]}" --print-uris "${want[@]}" | grep "^'" > /out/SOURCES.txt
apt-get install "${opts[@]}" --download-only -qq "${want[@]}"

# file names without ":" and "~", which FAT, exFAT and apt handle badly
for deb in /tmp/debs/*.deb; do
  name="$(dpkg-deb -f "$deb" Package)_$(dpkg-deb -f "$deb" Version)_$(dpkg-deb -f "$deb" Architecture).deb"
  mv "$deb" "/out/${name//[:~+]/-}"
done
cd /out
apt-ftparchive packages . > Packages
printf '%s\n' "$docker_ce" "$docker_cli" "$containerd" "$compose" > VERSIONS.txt
tar -cf - -- * >&3
