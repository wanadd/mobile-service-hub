"""Bounded explicit-price enrichment of Google Play public app cards."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal,InvalidOperation
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import threading
import urllib.request
import urllib.error
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from msh.android import PACKAGE
from msh.station_config import atomic_text

class Prices(HTMLParser):
    def __init__(self):
        super().__init__();self.values={"price":set(),"priceCurrency":set()}
    def handle_starttag(self,tag,attrs):
        if tag!="meta":return
        d=dict(attrs);key=d.get("itemprop")
        if key in self.values and d.get("content") is not None:self.values[key].add(d["content"])
    def price(self):
        p=self.values["price"];currencies=self.values["priceCurrency"]
        if len(p)!=1 or len(currencies)>1:return None
        raw=next(iter(p));currency=next(iter(currencies),"")
        if not re.fullmatch(r"\d{1,8}(?:\.\d{1,4})?",raw):return None
        amount=Decimal(raw)
        if currency and not re.fullmatch("[A-Z]{3}",currency):return None
        if amount>0 and not currency:return None
        return {"pricing":"paid" if amount>0 else "free","amount":raw,"currency":currency}

class Fixed(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError("Unexpected redirect")

def main():
    p=argparse.ArgumentParser();p.add_argument("--confirmed",action="store_true");p.add_argument("--limit",type=int,default=40);a=p.parse_args()
    if not a.confirmed or not 1<=a.limit<=60:p.error("Explicit bounded refresh required")
    path=Path("catalog/popular.json");data=json.loads(path.read_text(encoding="utf-8"))
    groups={}
    for row in data["apps"]:
        if row["store"]=="google" and row["pricing"]=="unknown" and PACKAGE.fullmatch(row["app_id"]):groups.setdefault(row["category"],[]).append(row)
    targets=[]
    for i in range(3):
        for rows in groups.values():
            if i<len(rows) and len(targets)<a.limit:targets.append(rows[i])
    stopped=threading.Event()
    def query(row):
        if stopped.is_set():return None
        url="https://play.google.com/store/apps/details?id="+row["app_id"]+"&hl=ru&gl=RU"
        try:
            with urllib.request.build_opener(Fixed()).open(urllib.request.Request(url,headers={"Accept-Encoding":"identity"}),timeout=12) as f:
                raw=f.read(4*1024*1024+1)
                if len(raw)>4*1024*1024:return None
            parser=Prices();parser.feed(raw.decode("utf-8"));return parser.price()
        except urllib.error.HTTPError as exc:
            if exc.code in (403,429):stopped.set()
            return None
        except (OSError,ValueError):return None
    confirmed=0
    with ThreadPoolExecutor(max_workers=2) as pool:
        for row,result in zip(targets,pool.map(query,targets)):
            if result:row.update(result);confirmed+=1
    data["price_coverage"]={"selected":len(targets),"confirmed":confirmed,"rate_limited":stopped.is_set()}
    atomic_text(path,json.dumps(data,ensure_ascii=False,indent=2))
    print(json.dumps(data["price_coverage"]))
if __name__=="__main__":main()
