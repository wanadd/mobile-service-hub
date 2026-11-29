"""HTTP handlers for the restricted runtime candidate, not a public server."""
from urllib.parse import urlsplit
from .core import Denied
from .postgres_full import admin_handler,api_handler

GET=frozenset({"/v2/overview","/v2/history","/v2/packages/catalog","/v2/station/check"})
POST=frozenset({"/v2/start","/v2/evidence","/v2/lookup","/v2/packages/download","/v2/packages/manifest","/v2/packages/observe","/v2/staff/login","/v2/staff/logout","/v2/staff/heartbeat","/v2/staff/activity/start","/v2/staff/activity/finish"})


def station_handler(core):
    if core.kind!="api":raise Denied("API runtime role required")
    base=api_handler(core);host=urlsplit(core.config.api_origin).netloc
    class Station(base):
        def dispatch(self,post):
            if self.client_address[0] not in ("127.0.0.1","::1") or self.headers.get_all("Host")!=[host]:return self.reply(403,{"error":"Proxy boundary"})
            if self.path not in (POST if post else GET):return self.reply(404,{"error":"Not found"})
            return super().dispatch(post)
    return Station


def management_handler(core):
    if core.kind!="admin":raise Denied("Admin runtime role required")
    base=admin_handler(core,core.config.admin_origin)
    host=urlsplit(core.config.admin_origin).netloc
    class Management(base):
        def do_GET(self):
            if self.client_address[0] not in ("127.0.0.1","::1") or self.headers.get_all("Host")!=[host]:return self.send(403,"Access denied")
            return super().do_GET()
        def do_POST(self):
            if self.client_address[0] not in ("127.0.0.1","::1") or self.headers.get_all("Host")!=[host] or self.headers.get_all("Origin")!=[core.config.admin_origin]:return self.send(403,"Access denied")
            return super().do_POST()
    return Management
