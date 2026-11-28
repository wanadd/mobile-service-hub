"""Refresh bounded public RuStore card metadata; not a binary downloader."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
import urllib.request
from urllib.parse import urlsplit
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from msh.android import PACKAGE
from msh.station_config import atomic_text

BASE="https://www.rustore.ru/catalog/"
CATEGORIES=("all","finance","state","tools","transport","purchases","social","entertainment","adsandservices","business","health","travelling","education","books","lifestyle","sport","news","parenting","pets","foodanddrink")
LIMIT=4*1024*1024
class CardParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.rows=[];self.package=None;self.fields=[];self.p=None
    def handle_starttag(self,tag,attrs):
        d=dict(attrs)
        if tag=="a":
            href=d.get("href","");package=href.removeprefix("/catalog/app/")
            self.package=package if d.get("data-testid")=="app-card" and href.startswith("/catalog/app/") and PACKAGE.fullmatch(package) else None
            self.fields=[];self.p=None
        elif self.package and tag=="p":self.p=[]
    def handle_data(self,data):
        if self.p is not None:self.p.append(data)
    def handle_endtag(self,tag):
        if tag=="p" and self.p is not None:
            self.fields.append(" ".join("".join(self.p).split()));self.p=None
        if tag=="a" and self.package:
            if len(self.fields)>=2 and 0<len(self.fields[0])<=300 and 0<len(self.fields[1])<=100:
                self.rows.append({"package":self.package,"name":self.fields[0],"category":self.fields[1]})
            self.package=None;self.p=None

class FixedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urlsplit(newurl)
        if u.scheme!="https" or u.netloc!="www.rustore.ru" or not u.path.startswith("/catalog/"):raise ValueError("Unexpected redirect")
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def fetch(category):
    try:
        with urllib.request.build_opener(FixedRedirect()).open(urllib.request.Request(BASE+category,headers={"Accept-Encoding":"identity","User-Agent":"MSH public catalog snapshot/1"}),timeout=15) as r:
            raw=r.read(LIMIT+1)
            if len(raw)>LIMIT:raise ValueError("Page too large")
            if raw.startswith(b"\x1f\x8b"):
                import io
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:raw=stream.read(LIMIT+1)
            if len(raw)>LIMIT:raise ValueError("Page too large")
        parser=CardParser();parser.feed(raw.decode("utf-8"));return category,parser.rows
    except (OSError,ValueError):return category,[]

def main():
    p=argparse.ArgumentParser();p.add_argument("--confirmed",action="store_true");p.add_argument("--output",type=Path,default=Path("catalog/rustore_sources.json"));p.add_argument("--pages",type=int,default=1);a=p.parse_args()
    if not a.confirmed:p.error("explicit public metadata refresh confirmation required")
    if not 1<=a.pages<=5:p.error("bounded refresh: 1–5 pages per category")
    # Public pagination only, with bounded concurrency and a short pause between waves.
    results=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for page in range(1,a.pages+1):
            paths=[c if page==1 else c+"/page-"+str(page) for c in CATEGORIES]
            results.extend(pool.map(fetch,paths))
            if page<a.pages:time.sleep(2)
    rows={};coverage={}
    if a.output.is_file():
        from msh.android_sources import load_snapshot
        for source in load_snapshot(a.output):
            rows[source.package]={"package":source.package,"name":source.name,"category":source.category}
    for category,items in results:
        coverage[category]=len(items)
        for item in items:
            if len(rows)<5000 or item["package"] in rows:rows[item["package"]]=item
    print(json.dumps({"pages":coverage,"unique":len(rows)},ensure_ascii=False))
    if not any(coverage.values()) or len(rows)<100:raise SystemExit("Insufficient metadata; previous snapshot retained")
    atomic_text(a.output,json.dumps({"schema":1,"source":BASE,"categories":coverage,"apps":list(rows.values())},ensure_ascii=False,indent=2))
if __name__=="__main__":main()
