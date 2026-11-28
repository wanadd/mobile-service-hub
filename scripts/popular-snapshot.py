"""Fetch public category listings and official Apple top charts. No APK/IPA access."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from html.parser import HTMLParser
import json
from pathlib import Path
import sys
import urllib.request
import unicodedata
from urllib.parse import urlsplit,parse_qs
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from msh.popular_catalog import App,CATEGORIES,EXTRA_GOOGLE
from msh.android import PACKAGE
from msh.station_config import atomic_text
from decimal import Decimal

LIMIT=5*1024*1024
def clean_name(value):
    return " ".join("".join(c for c in value if unicodedata.category(c) not in ("Cf","Cc") or c.isspace()).split())
class Fixed(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw):raise ValueError("Unexpected redirect")
def get(url):
    with urllib.request.build_opener(Fixed()).open(urllib.request.Request(url,headers={"Accept-Encoding":"identity"}),timeout=15) as r:
        raw=r.read(LIMIT+1)
        if len(raw)>LIMIT:raise ValueError("Response too large")
        if raw[:2]==b"\x1f\x8b":
            import gzip,io
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as s:raw=s.read(LIMIT+1)
        if len(raw)>LIMIT:raise ValueError("Response too large")
        return raw

def apple(task):
    genre,category,pricing=task
    url=f"https://itunes.apple.com/ru/rss/top{pricing}applications/limit=25/genre={genre}/json"
    data=json.loads(get(url))["feed"].get("entry",[])
    if isinstance(data,dict):data=[data]
    result=[]
    for rank,e in enumerate(data[:25],1):
        price=e["im:price"]["attributes"]; amount=price["amount"]; currency=price["currency"]
        if (Decimal(amount)>0)!=(pricing=="paid"):continue
        result.append(App("apple",e["id"]["attributes"]["im:id"],clean_name(e["im:name"]["label"]),category,pricing,amount,currency,rank,url))
    return result

class Cards(HTMLParser):
    def __init__(self,category,url):
        super().__init__(convert_charrefs=True);self.category=category;self.url=url;self.package=None;self.name=None;self.rows={}
    def handle_starttag(self,tag,attrs):
        d=dict(attrs)
        if tag=="a":
            u=urlsplit(d.get("href",""));p=parse_qs(u.query).get("id",[""])[0]
            self.package=p if not u.netloc and u.path=="/store/apps/details" and PACKAGE.fullmatch(p) else None;self.name=None
        elif self.package and tag=="div" and d.get("title") and self.name is None:
            self.name=clean_name(d["title"])
    def handle_endtag(self,tag):
        if tag=="a" and self.package:
            if self.name and len(self.name)<=300:self.rows.setdefault(self.package,App("google",self.package,self.name,self.category,"unknown",source=self.url))
            self.package=None;self.name=None
def google(task):
    code,category=task
    url="https://play.google.com/store/apps/category/"+code+"?hl=ru&gl=RU"
    p=Cards(category,url);p.feed(get(url).decode("utf-8"));return list(p.rows.values())
def main():
    p=argparse.ArgumentParser();p.add_argument("--confirmed",action="store_true");a=p.parse_args()
    if not a.confirmed:p.error("Explicit public metadata refresh confirmation required")
    tasks=[("apple",g,c,m) for g,(c,_) in CATEGORIES.items() for m in ("free","paid")]
    google_categories={code:c for c,code in CATEGORIES.values() if code};google_categories.update(EXTRA_GOOGLE)
    tasks += [("google",code,c) for code,c in google_categories.items()]
    def work(task):
        try:
            rows=apple(task[1:]) if task[0]=="apple" else google(task[1:])
            return task,rows
        except Exception:return task,[]
    rows={};coverage={}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for task,apps in pool.map(work,tasks):
            coverage["/".join(task)]=len(apps)
            for app in apps:rows[(app.store,app.app_id,app.category)]=asdict(app)
    if len(rows)<100:raise SystemExit("Insufficient snapshot; previous data retained")
    atomic_text(Path("catalog/popular.json"),json.dumps({"schema":1,"region":"RU","observed":"2026-11-28","coverage":coverage,"apps":list(rows.values())},ensure_ascii=False,indent=2))
    print(json.dumps({"entries":len(rows),"pages":len(tasks),"successful":sum(n>0 for n in coverage.values()),"coverage":coverage},ensure_ascii=False))
if __name__=="__main__":main()
