import json,sqlite3,os,tempfile,unittest,logging,urllib.parse
from unittest.mock import Mock,MagicMock,patch
from frigate.models import *
from frigate.models import User
from frigate.test.http_api.base_http_test import AuthTestClient,BaseTestHttp
from frigate.api.auth import hash_password
from frigate.config import FrigateConfig
logging.disable(logging.CRITICAL)
def rows(log):
    c=sqlite3.connect(f"file:{log._db_path}?mode=ro",uri=True);c.row_factory=sqlite3.Row
    return [dict(r) for r in c.execute("select * from action_log order by seq")]
def show(t,log,n=0):
    print(f"P| == {t}")
    for r in rows(log)[n:]:
        print("P|   ",{k:v for k,v in r.items() if v is not None and k not in('hash','prev_hash','ts_ms','via','seq')})
V={"remote-user":"bob","remote-role":"viewer"}
class P(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event,Recordings,ReviewSegment,User,Timeline])
        self.minimal_config["auth"]={"enabled":True,"failed_login_rate_limit":None}
        self.app=self.create_app(enforce_default_admin=True); self.app.dependency_overrides.clear()
        self.app.config_publisher=Mock()
        self.c=AuthTestClient(self.app,raise_server_exceptions=False,follow_redirects=False); self.log=self.app.action_log
        d=tempfile.mkdtemp(); self.cfg=os.path.join(d,'config.yml')
        import ruamel.yaml
        ruamel.yaml.YAML().dump(self.minimal_config,open(self.cfg,'w'))
        p=patch("frigate.api.app.find_config_file",return_value=self.cfg);p.start();self.addCleanup(p.stop)
    def test_01_xff(self):
        h={"x-forwarded-for":"6.6.6.6, 192.168.1.40"}
        self.c.get("/keyframe_analysis?camera=x",headers=h)
        self.c.post("/login",json={"user":"zz","password":"x"},headers=h)
        self.c.put("/config/set",json={"requires_restart":0,"config_data":{"ui":{"order":1}}},headers={"x-forwarded-for":"totally-not-an-ip"})
        show("forged XFF: probe vs login vs config",self.log)
    def test_02_exception(self):
        self.insert_mock_event("e1")
        with patch("frigate.api.event.delete_single_event",side_effect=RuntimeError("boom")):
            r=self.c.delete("/events/e1")
        r2=self.c.get("/front_door/latest.jpg")
        print("P| codes",r.status_code,r2.status_code); show("handler throws",self.log)
    def test_03_camera_change_false_ok(self):
        r=self.c.put("/config/set",json={"requires_restart":0,"config_data":{"cameras":{"front_door":{"detect":{"fps":"banana"}}}}})
        print("P| invalid config",r.status_code); show("invalid save",self.log)
    def test_04_query_camera(self):
        r=self.c.put("/config/set?cameras.front_door.detect.fps=7",json={"requires_restart":0})
        print("P|",r.status_code, 'fps: 7' in open(self.cfg).read()); show("camera changed via query",self.log)
    def test_05_dbpath_bypass(self):
        q=urllib.parse.quote("{'path': '/config/action_log/action_log.db'}")
        r=self.c.put(f"/config/set?database={q}",json={"requires_restart":0})
        print("P| dict-literal bypass",r.status_code,r.text[:150], 'action_log.db' in open(self.cfg).read())
        r=self.c.put("/config/set",json={"requires_restart":0,"config_data":{"database":{"path":"/config/action_log/action_log.db-wal"}}})
        print("P| -wal",r.status_code)
        r=self.c.post("/config/save?save_option=saveonly",content="database:\nmqtt:\n  host: x\ncameras: {}\n",headers={"content-type":"text/plain"})
        print("P| database: null",r.status_code,r.text[:200])
    def test_06_users(self):
        n=0
        r=self.c.post("/users",json={"username":"eve","password":"Sup3rS3cretPw!!","role":"admin"});print("P|",r.status_code)
        r=self.c.put("/users/eve/role",json={"role":"viewer"});print("P|",r.status_code)
        show("users",self.log)
    def test_07_bulk(self):
        for i in("a1","a2"): self.insert_mock_event(i)
        r=self.c.request("DELETE","/events/",json={"event_ids":["a1","a2"]});print("P|",r.status_code,r.text[:100])
        r=self.c.post("/exports/delete",json={"ids":["x1"]});print("P|",r.status_code)
        r=self.c.post("/reviews/delete",json={"ids":["x1"]});print("P|",r.status_code)
        r=self.c.request("DELETE","/events/",json={"event_ids":["nope"]});print("P| partial/none deleted",r.status_code,r.text[:120])
        show("bulk",self.log)
    def test_08_denied(self):
        a=self.c.get("/logs/frigate",headers=V).status_code
        b=self.c.get("/config/raw",headers=V).status_code
        c=self.c.post("/restart",headers=V).status_code
        d=self.c.put("/config/set",json={"requires_restart":0,"config_data":{}},headers=V).status_code
        e=self.c.delete("/recordings/start/1/end/2",headers=V).status_code
        f=self.c.delete("/cameras/front_door",headers=V).status_code
        g=self.c.delete("/events/e1",headers=V).status_code
        h=self.c.post("/restart",headers={**V,"origin":"http://x"}).status_code
        print("P| viewer codes logs,raw,restart,config,recdel,camdel,evdel,csrf",a,b,c,d,e,f,g,h); show("viewer denied",self.log)
    def test_09_view_after_error(self):
        self.insert_mock_event("e1")
        with patch("frigate.api.media.os.path.exists",return_value=False):
            a=self.c.get("/events/nope/snapshot.jpg").status_code
        b=self.c.get("/events/e1/thumbnail.webp").status_code
        c=self.c.get("/events/e1/snapshot.jpg?download=true").status_code
        print("P| ",a,b,c); show("404 then real view / download=true",self.log)
    def test_10_weird(self):
        for u in("/vod/front_door/start/1e300/end/1e301","/front_door/start/1e300/end/1e301/clip.mp4","/front_door/start/nan/end/inf/clip.mp4","/vod/front_door/start/1/end/2","/%FFx/latest.jpg"):
            n=len(rows(self.log)); r=self.c.get(u); print("P|",u,r.status_code,r.text[:90]); show("",self.log,n)
    def test_11_logoutflood(self):
        for _ in range(50): self.c.cookies.clear(); self.c.get("/logout",headers={"remote-user":"","remote-role":""})
        print("P| rows after 50 unauthenticated logouts",len(rows(self.log)))
        for i in range(20): self.c.get("/keyframe_analysis?camera=x",headers={**V,"x-forwarded-for":f"9.9.9.{i}"})
        for i in range(30): self.c.get("/logs/frigate2",headers={**V,"x-forwarded-for":f"8.9.9.{i}"})
        print("P| rows denied w/ rotating XFF",sum(r['action']=='access.denied' for r in rows(self.log)))
    def test_12_forged_login_prefix(self):
        r=self.c.get("/loginx/a/clip.mp4",headers={"remote-user":"director","remote-role":"admin"});print("P|",r.status_code);show("forged via /api/login* prefix",self.log)
    def test_13_internal(self):
        self.c.get("/keyframe_analysis?camera=x",headers={"remote-user":"anonymous","remote-role":"admin"});show("internal",self.log)
    def test_14_secrets(self):
        S=["TopSecretPw77","hunter2zz","tokABCDEF123"]
        User.insert({User.username:"admin",User.role:"admin",User.password_hash:hash_password(S[0])}).execute()
        r=self.c.post("/login",json={"user":"admin","password":S[0]}); tok=r.cookies.get(self.app.frigate_config.auth.cookie_name); print("P| login",r.status_code,bool(tok))
        if tok: S.append(tok)
        self.c.post("/login",json={"user":S[1],"password":S[1]})
        self.c.put("/users/admin/password",json={"password":S[1]+"LongEnough1!","old_password":S[0]})
        self.c.put("/config/set",json={"requires_restart":0,"config_data":{"cameras":{"front_door":{"ffmpeg":{"inputs":[{"path":f"rtsp://u:{S[1]}@h/1","roles":["detect"]}]},"onvif":{"password":S[1]}}},"mqtt":{"password":S[1]}}})
        self.c.put(f"/config/set?cameras.front_door.onvif.password={S[1]}",json={"requires_restart":0})
        for u in(f"/go2rtc/streams/cam?src=rtsp://u:{S[1]}@h/1",): 
            with patch("frigate.api.camera.requests"): self.c.put(u)
        self.c.post("/reolink/detect",json={"host":"h","username":"u","password":S[1]})
        self.c.get("/keyframe_analysis?camera=rtsp://u:%s@h"%S[1])
        self.c.post("/config/save?save_option=saveonly",content=f"mqtt:\n  password: {S[1]}\n  host: x\ncameras: {{}}\n",headers={"content-type":"text/plain"})
        self.c.get("/logout",headers={"cookie":f"frigate_token={S[2]}"})
        self.c.get(f"/events/{S[2]}/clip.mp4?token={S[2]}x")
        for suf in("","-wal","-shm"):
            p=self.log._db_path+suf
            if os.path.exists(p):
                b=open(p,'rb').read(); print("P| secretscan",suf or 'db',len(b),[(s[:12],b.count(s.encode())) for s in S])
        show("secrets rows",self.log)
    def test_15_failedcount(self):
        for i in range(60): self.c.post("/login",json={"user":"zz","password":"x"})
        rs=rows(self.log); print("P| 60 failures -> rows",len(rs),rs[-1]['details'])
    def test_16_manyfields(self):
        d={f"field_{i:03}":{"enabled":True} for i in range(300)}
        self.c.put("/config/set",json={"requires_restart":0,"config_data":{"cameras":{"front_door":{"zones":d}}}}); show("300 fields",self.log)
    def test_20_group_swallows_success(self):
        a=self.c.get("/front_door/recordings/1/snapshot.jpg",headers=V).status_code
        b=[self.c.get("/preview/front_door/start/1/end/2/frames",headers=V).status_code for _ in range(3)]
        print("P| first",a,"then",b); show("error first, successes after",self.log)
    def test_21_vod_evasion(self):
        self.c.get("/vod/front_door/start/1e300/end/1e301",headers=V)
        from frigate.api import media
        n=len(rows(self.log))
        for h in (1,50000,90000): print("P| vod",self.c.get(f"/vod/front_door/start/{h}/end/{h+9}",headers=V).status_code)
        print("P| archive rows",len(rows(self.log))-n)
    def test_22_vacuous_secret_test(self):
        self.c.post("/login",json={"user":"zz","password":"x"})
        b=open(self.log._db_path,'rb').read(); w=open(self.log._db_path+'-wal','rb').read()
        print("P| 'auth.login_failed' in db file:",b.count(b"auth.login_failed"),"in -wal:",w.count(b"auth.login_failed"))
    def test_23_login_forged(self):
        self.c.post("/login",json={"user":"zz","password":"x"},headers={"remote-user":"director","remote-role":"admin"}); show("failed login with forged Remote-User",self.log)
    def test_24_success_swallowed(self):
        from frigate.const import CACHE_DIR
        os.makedirs(os.path.join(CACHE_DIR,"preview_frames"),exist_ok=True)
        a=self.c.get("/front_door/recordings/1/snapshot.jpg",headers=V).status_code
        b=[self.c.get("/preview/front_door/start/1/end/2/frames",headers=V).status_code for _ in range(3)]
        print("P| first",a,"then",b); show("error first, successes after",self.log)
        n=len(rows(self.log)); c=self.c.get("/preview/front_door/start/1/end/2/frames",headers={**V,"remote-user":"al"}).status_code; print("P| control (other user, no error first)",c); show("control",self.log,n)
