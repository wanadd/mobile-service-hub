"""Isolated synthetic demonstration; never uses real devices or money."""
import json,tempfile
from pathlib import Path
from .core import Core

def main():
    with tempfile.TemporaryDirectory() as tmp:
        c=Core(Path(tmp)/'demo.db'); c.catalog_app('demo.app','Synthetic App','ios','DEMO only')
        for plan in ('internal','wallet','credits','unlimited'):
            o=c.org('DEMO '+plan,plan,30 if plan=='unlimited' else None); t=c.station(o,'DEMO shop','DEMO operator','DEMO PC')['token']
            if plan=='wallet': c.topup(o,'wallet',50000,'DEMO wallet')
            if plan=='credits': c.topup(o,'credits',10,'DEMO credits')
            for i,ok in enumerate((True,True,False)):
                x=c.start(t,str(i),'app.install','ios',os='DEMO',model='DEMO',method='simulation',app='demo.app'); c.finish(t,x['id'],'succeeded' if ok else 'failed',verified=ok,reason=None if ok else 'installer')
        print(json.dumps({'demo':True,**c.stats()},ensure_ascii=False,indent=2))
if __name__=='__main__': main()
