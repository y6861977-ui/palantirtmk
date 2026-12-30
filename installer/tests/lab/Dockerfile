# A "customer computer" with systemd. Packages that Docker needs but a fresh
# server lacks (iptables and others) are left out on purpose.
ARG BASE
FROM $BASE
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    systemd systemd-sysv udev dbus iproute2 e2fsprogs procps kmod sudo \
    lvm2 xfsprogs cryptsetup-bin parted >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && ! command -v iptables
ENV container=docker
STOPSIGNAL SIGRTMIN+3
CMD ["bash", "/lab/boot.sh"]
