import asyncio,sqlite3,threading,time,socket,json,unittest,logging,sys,statistics,os
import http.client
from unittest.mock import patch,Mock
import uvicorn
from frigate.models import *
from frigate.test.http_api.base_http_test import BaseTestHttp
logging.disable(logging.CRITICAL)
H={"remote-user":"admin","remote-role":"admin"}
def req(port,m,p,h=H,body=None):
    c=http.client.HTTPConnection("127.0.0.1",port,timeout=60); t=time.perf_counter()
    c.request(m,p,body=json.dumps(body) if body is not None else None,headers={**h,"content-type":"application/json"}); r=c.getresponse(); r.read(); c.close()
    return r.status,time.perf_counter()-t
class L(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event,Recordings,ReviewSegment,Timeline]); self.app=self.create_app(enforce_default_admin=True)
        self.app.config_publisher=Mock()
        s=uvicorn.Server(uvicorn.Config(self.app,host="127.0.0.1",port=0,log_level="critical")); th=threading.Thread(target=s.run,daemon=True); th.start()
        while not s.started: time.sleep(.05)
        self.port=s.servers[0].sockets[0].getsockname()[1]; self.addCleanup(lambda:(setattr(s,'should_exit',True),th.join(10)))
    def perf(self):
        for n,(m,p,b) in {"version":("GET","/version",None),"config":("GET","/config",None),"view-404":("GET","/preview/bogus/thumbnail.jpg",None),"strict delete":("DELETE","/events/nope",None)}.items():
            ts=[]
            for i in range(200): s,t=req(self.port,m,p,{**H,"remote-user":f"p{i}"},body=b); ts.append(t*1000)
            ts.sort(); print(f"P| perf {n} {s} median {ts[100]:.1f}ms p95 {ts[190]:.1f}ms")
    def test_perf(self): self.perf()
    if hasattr(__import__('frigate.action_log',fromlist=['x']),'__name__') and os.getcwd()=='/src':
        def rows(self):
            c=sqlite3.connect(f"file:{self.app.action_log._db_path}?mode=ro",uri=True)
            return c.execute("select action,phase,result,ip,object_id,camera from action_log order by seq").fetchall()
        def test_disconnect(self):
            done=[]
            async def slow(e,r):
                await asyncio.sleep(1.5); done.append(e); return {"success":True,"message":""}
            with patch("frigate.api.event.delete_single_event",slow):
                s=socket.create_connection(("127.0.0.1",self.port)); s.sendall(b"DELETE /events/zz HTTP/1.1\r\nHost: x\r\nremote-user: admin\r\nremote-role: admin\r\nx-forwarded-for: 6.6.6.6, 10.0.0.9\r\n\r\n"); time.sleep(.5); s.close(); time.sleep(3)
            print("P| disconnect during handler: handler completed",done,self.rows())
            n=len(self.rows())
            lock=sqlite3.connect(self.app.action_log._db_path,isolation_level=None); lock.execute("BEGIN IMMEDIATE")
            with patch("frigate.api.event.delete_single_event",slow):
                s=socket.create_connection(("127.0.0.1",self.port)); s.sendall(b"DELETE /events/yy HTTP/1.1\r\nHost: x\r\nremote-user: admin\r\nremote-role: admin\r\n\r\n"); time.sleep(.3); s.close(); time.sleep(.7); lock.execute("ROLLBACK"); time.sleep(4)
            print("P| disconnect while start waits: ",done,self.rows()[n:])
        def test_lock(self):
            lock=sqlite3.connect(self.app.action_log._db_path,isolation_level=None); lock.execute("BEGIN IMMEDIATE")
            out=[]
            def bg(m,p,h): out.append((p,*req(self.port,m,p,h)))
            th=[threading.Thread(target=bg,args=("GET","/preview/bogus/thumbnail.jpg",{**H,"remote-user":f"u{i}"})) for i in range(80)]+[threading.Thread(target=bg,args=("DELETE","/events/q",H)) ]
            [t.start() for t in th]; time.sleep(.3); v=[]
            t0=time.time()
            while time.time()-t0<4: v.append(req(self.port,"GET","/version")[1]*1000); time.sleep(.02)
            [t.join() for t in th]; lock.execute("ROLLBACK")
            views=sorted(o[2] for o in out if "thumb" in o[0])
            print(f"P| locked log: /version max {max(v):.0f}ms median {statistics.median(v):.1f}; views wait min {views[0]:.1f}s median {views[40]:.1f}s max {views[-1]:.1f}s; delete",[o for o in out if o[0]=='/events/q'], 'cpus',os.cpu_count())
            print("P| after recovery same users view again; rows:",[req(self.port,"GET","/preview/bogus/thumbnail.jpg",{**H,"remote-user":f"u{i}"})[0] for i in range(3)],len(self.rows()))
