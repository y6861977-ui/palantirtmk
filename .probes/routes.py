import unittest,sys,inspect
from fastapi.routing import _IncludedRouter
from frigate.test.http_api.base_http_test import BaseTestHttp
from frigate.models import *
from frigate.action_log.catalogue import *
class T(BaseTestHttp):
    def setUp(self): pass
    def tearDown(self): pass
    def test(self):
        super().setUp(models=[Event])
        app=self.create_app()
        seen=set()
        def walk(rs):
            for r in rs:
                if isinstance(r,_IncludedRouter):
                    for c in r.effective_candidates(): walk([c.original_route])
                    continue
                for m in getattr(r,'methods',None) or []:
                    try: s=lookup(m,r.path)
                    except KeyError: s='MISSING'
                    seen.add((r.path,m))
                    d='NOLOG' if s is None else s if isinstance(s,str) else f"{s.action}/{s.type}/{s.special or ''} cam={s.camera_param} obj={s.object_param}"
                    e=r.endpoint
                    print('R|',m,r.path,'|',d,'|',e.__module__.split('.')[-1]+'.'+e.__name__, 'async' if inspect.iscoroutinefunction(e) else 'sync')
                if not getattr(r,'methods',None): print('R| OTHER',r)
        walk(app.router.routes)
        for k in CATALOGUE:
            if k not in seen: print('R| STALE',k)
        for p in NO_LOG:
            if (p,'GET') not in seen: print('R| STALE-NOLOG',p)
