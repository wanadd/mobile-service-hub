"""Explicitly gated loopback-only service process for a supervised deployment.

No database provisioning, public listener, automatic restart or release signing.
System service manager is responsible for bounded restart and process isolation.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import threading
from .core import Denied
from .production_runtime import ProductionCandidate,private_path
from .production_routes import station_handler,management_handler
from .production_preflight import evaluate
from .release import decode
from .server import BoundedServer


def read_document(path):
    p=private_path(str(Path(path).absolute()),secret=True)
    if p.stat().st_size>65536:raise ValueError("Configuration too large")
    return decode(p.read_bytes())


def create_server(core,kind,*,port=None):
    if kind not in ("api","admin") or core.kind!=kind:raise Denied("Wrong service role")
    # Port override is a test seam; CLI never accepts it.
    selected=(8770 if kind=="api" else 8780) if port is None else port
    base=station_handler(core) if kind=="api" else management_handler(core)
    class Health(base):
        def do_GET(self):
            if self.path not in ("/internal/health/live","/internal/health/ready"):
                return super().do_GET()
            # Public proxy hostnames cannot access this endpoint. No payload or
            # credentials are exposed, even when a local process probes it.
            allowed=self.client_address[0]=="127.0.0.1" and self.headers.get_all("Host")==["127.0.0.1:"+str(self.server.server_port)]
            ok=False
            if allowed:
                try:ok=self.path.endswith("/live") or bool(core.readiness())
                except Exception:ok=False
            raw=json.dumps({"ok":ok}).encode("ascii")
            self.send_response(200 if ok else 503 if allowed else 404)
            self.send_header("Content-Type","application/json");self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=BoundedServer(("127.0.0.1",selected),Health)
    server.daemon_threads=False;server.block_on_close=True
    return server


def serve(core,kind):
    server=create_server(core,kind)
    stopping=threading.Event()
    def stop(signum,frame):
        if not stopping.is_set():
            stopping.set();threading.Thread(target=server.shutdown,daemon=True).start()
    previous={s:signal.signal(s,stop) for s in (signal.SIGINT,signal.SIGTERM)}
    try:
        print(json.dumps({"service":kind,"state":"listening_loopback"}),flush=True)
        server.serve_forever(poll_interval=.25)
    finally:
        server.server_close()
        for s,h in previous.items():signal.signal(s,h)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("kind",choices=("api","admin"));p.add_argument("configuration");p.add_argument("acceptance");p.add_argument("--confirmed-start",action="store_true",required=True);a=p.parse_args()
    os.umask(0o077)
    try:
        # Gate before connecting or binding; static readiness remains blocked.
        report=evaluate(read_document(a.acceptance))
        if not report["ready"]:raise Denied("Production acceptance incomplete")
        core=ProductionCandidate(read_document(a.configuration),confirmed=True,kind=a.kind)
        try:serve(core,a.kind)
        finally:core.close()
    except Exception as e:raise SystemExit("Service start failed: "+type(e).__name__) from None


if __name__=="__main__":main()
