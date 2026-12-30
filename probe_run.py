import subprocess, sys, time, urllib.request, urllib.error, re

OFFER = """v=0
o=- 4611733055408471498 2 IN IP4 127.0.0.1
s=-
t=0 0
a=group:BUNDLE 0
a=msid-semantic: WMS
m=video 9 UDP/TLS/RTP/SAVPF 96
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=ice-ufrag:test
a=ice-pwd:abcdefghijklmnopqrstuvwx
a=fingerprint:sha-256 00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00
a=setup:actpass
a=mid:0
a=recvonly
a=rtpmap:96 H264/90000
"""

def probe(path, label):
    p = subprocess.Popen(["go2rtc", "-config", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:1984/api/webrtc?src=cam",
            data=OFFER.encode(),
            headers={"Content-Type": "application/sdp"},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=8)
            answer = resp.read().decode()
            cands = re.findall(r"a=candidate:[^\r\n]+", answer)
            print(f"--- {label}: {len(cands)} candidates ---")
            for c in cands:
                print("   ", c)
        except urllib.error.HTTPError as err:
            print(label, "HTTP", err.code, err.read()[:200])
    finally:
        p.terminate()
        try:
            p.wait(timeout=3)
        except Exception:
            p.kill()

probe("/tmp/probe_old_stun.yaml", "EMPTY candidates (generated default)")
probe("/tmp/probe_new_local.yaml", "NEW (container IP :8555)")
