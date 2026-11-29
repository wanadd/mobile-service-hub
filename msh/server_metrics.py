"""Process-local bounded metrics. Never log credentials, payloads or raw paths."""
import threading
import time
from collections import Counter
from .db_safety import readonly

PATHS=frozenset(("/v1/services","/v1/balance","/v1/operations/start","/v1/operations/finish","/v2/overview","/v2/history","/v2/start","/v2/evidence","/v2/lookup","/v2/packages/catalog","/v2/packages/download","/v2/packages/manifest","/v2/packages/observe","/v2/staff/login","/v2/staff/logout","/v2/staff/heartbeat","/v2/staff/activity/start","/v2/staff/activity/finish"))
BUCKETS=(10,50,100,250,500,1000,5000,30000)
PATHS=PATHS|{"/v2/station/check"}

class Metrics:
    def __init__(self):
        self.lock=threading.Lock();self.started=time.monotonic();self.responses=Counter();self.latency=Counter();self.rejected=0
    def observe(self,path,status,elapsed):
        key=path if path in PATHS else "other"
        bucket=next((x for x in BUCKETS if elapsed*1000<=x),"+Inf")
        with self.lock:
            self.responses[(key,int(status))]+=1
            self.latency[(key,str(bucket))]+=1
    def overload(self):
        with self.lock:self.rejected+=1
    def snapshot(self):
        with self.lock:
            return {"uptime_seconds":int(time.monotonic()-self.started),"overload_dropped":self.rejected,
                    "responses":[{"endpoint":p,"status":s,"count":n} for (p,s),n in sorted(self.responses.items())],
                    "latency_non_cumulative_ms":[{"endpoint":p,"upper_ms":b,"count":n} for (p,b),n in sorted(self.latency.items())]}
def ready(core):
    probe=getattr(core,"readiness",None)
    if probe is not None:return probe()
    db=readonly(core.path)
    try:
        db.execute("PRAGMA busy_timeout=1000")
        return bool(db.execute("SELECT 1 FROM service LIMIT 1").fetchone())
    finally:db.close()
