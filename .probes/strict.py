import json,sqlite3,os,re,unittest,logging,time
from unittest.mock import Mock
from fastapi.routing import _IncludedRouter
from frigate.models import *
from frigate.models import User
from frigate.action_log import ActionLogUnavailable
from frigate.action_log.catalogue import *
from frigate.test.http_api.base_http_test import AuthTestClient,BaseTestHttp
logging.disable(logging.CRITICAL)
def routes(app):
    out=[]
    def walk(rs):
        for r in rs:
            if isinstance(r,_IncludedRouter):
                for c in r.effective_candidates(): walk([c.original_route])
            elif getattr(r,'methods',None): out.append(r)
    walk(app.router.routes); return out
class S(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event,Recordings,ReviewSegment,User,Timeline]); self.app=self.create_app(enforce_default_admin=True)
        self.c=AuthTestClient(self.app,raise_server_exceptions=False,follow_redirects=False); self.called=[]
        self.log=self.app.action_log
    def arm(self):
        import fastapi.routing as fr
        async def f(*,dependant,values,is_coroutine): self.called.append(1); return {}
        self.orig=fr.run_endpoint_function; fr.run_endpoint_function=f
        self.addCleanup(setattr,fr,'run_endpoint_function',self.orig)
    def sweep(self,name,strict):
        res={}
        for r in self.rs:
            for m in r.methods:
                if m=='HEAD': continue
                try: s=lookup(m,r.path)
                except KeyError: continue
                kind='nolog' if s is None else 'special:'+s.special if s.special else s.type
                if (kind=='strict')!=strict: continue
                p=re.sub(r'\{camera_name\}','front_door',r.path); p=re.sub(r'\{(extension|format)\}','jpg',p); p=re.sub(r'\{[^}]+\}','1',p)
                self.called.clear(); t=time.time()
                x=self.c.request(m,p,json={} if m!='GET' else None)
                res.setdefault((x.status_code,bool(self.called)),[]).append(f"{m} {r.path}[{kind}]")
        for k,v in sorted(res.items(),key=str): print("P|",name,'strict' if strict else 'other',"status/handler-ran",k,len(v), v if len(v)<9 else '')
    def test(self):
        self.rs=routes(self.app); 
        # real handlers with strict: only safe because refused
        self.app.action_log=ActionLogUnavailable(); self.sweep("unavailable REAL handlers",True)
        self.arm()
        self.sweep("unavailable stubbed",True); self.sweep("unavailable stubbed",False)
        self.app.action_log=self.log; self.sweep("healthy stubbed",True); 
        self.log._conn.execute("PRAGMA query_only=ON"); self.sweep("readonly conn",True)
        self.log._conn.execute("PRAGMA query_only=OFF"); self.log._conn.close(); self.sweep("closed conn",True); self.sweep("closed conn",False)
