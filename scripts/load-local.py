"""Synthetic local concurrency rehearsal; never points at a real server."""
import json
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from urllib.request import urlopen
from msh.admin import Admin
from msh.client import Client
from msh.server import BoundedServer,handler
from msh.db_safety import inspect

def main():
    with tempfile.TemporaryDirectory(prefix="msh-load-") as tmp:
        a=Admin(Path(tmp)/"load.db")
        org=a.org("Synthetic load","wallet");a.topup(org,"wallet",10000000,"synthetic")
        a.catalog_app("org.example.test","Synthetic","android","test")
        stations=[a.station(org,f"Shop {i}",f"Seller {i}","PC") for i in range(8)]
        server=BoundedServer(("127.0.0.1",0),handler(a));thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        url=f"http://127.0.0.1:{server.server_port}"
        latencies=[];requests=[]
        try:
            clients=[Client(url,s["token"]) for s in stations]
            for i in range(200):
                c=clients[i%8];request=uuid.uuid4().hex
                data={"request":request,"service":"app.install","platform":"android","method":"apk_verified","expected_count":1,"quote":{"plan":"wallet","price":14900,"units":1},"app":"org.example.test"}
                requests.append((c,data))
            # Each logical reserve is submitted twice; there must be one operation.
            items=[item for item in requests for _ in range(2)]
            def call(item):
                c,data=item;t=time.monotonic()
                result=c.req("/v2/start",data)
                return result["id"],(time.monotonic()-t)*1000
            start=time.monotonic()
            with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(call,items))
            elapsed=time.monotonic()-start
            ids=[x[0] for x in results];latencies=sorted(x[1] for x in results)
            with a.tx() as db:
                operations=db.execute("SELECT count(*) FROM operation").fetchone()[0]
                balance=db.execute("SELECT wallet FROM org WHERE id=?",(org,)).fetchone()[0]
            with urlopen(url+"/health/metrics",timeout=5) as f:metrics=json.load(f)
            checks=inspect(a.path)["ok"]
            assert operations==200 and len(set(ids))==200 and balance==10000000-200*14900 and checks
            report={"backend":"SQLite","workers":8,"http_requests":len(items),"logical_operations":operations,
                    "elapsed_seconds":round(elapsed,3),"requests_per_second":round(len(items)/elapsed,1),
                    "p50_ms":round(latencies[len(latencies)//2],2),"p95_ms":round(latencies[int(len(latencies)*.95)-1],2),
                    "overload_dropped":metrics["overload_dropped"],"integrity_ok":checks,"synthetic_only":True}
            print(json.dumps(report,indent=2))
        finally:server.shutdown();server.server_close();thread.join(5)
if __name__=="__main__":main()
