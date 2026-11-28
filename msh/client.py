import argparse,json,os,urllib.request,re
from urllib.parse import urlsplit
from .devices import scan_android,scan_ios
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw): return None
class Client:
    def __init__(self,url,token):
        if not isinstance(url,str) or len(url)>2048 or any(ord(c)<=32 or c=='\\' for c in url): raise ValueError('Invalid server URL')
        u=urlsplit(url)
        if not u.hostname or u.username or u.password or u.path not in ('','/') or u.query or u.fragment or (u.scheme!='https' and not(u.scheme=='http' and u.hostname in ('127.0.0.1','localhost','::1'))): raise ValueError('HTTPS required outside localhost')
        if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}',token): raise ValueError('MSH_TOKEN required')
        if u.port is not None and not 1<=u.port<=65535: raise ValueError('Invalid port')
        self.url=url.rstrip('/'); self.token=token
    def req(self,path,data=None):
        if not isinstance(path,str) or not re.fullmatch(r'/v[12]/[a-z/]+',path): raise ValueError('Invalid API path')
        r=urllib.request.Request(self.url+path,data=None if data is None else json.dumps(data).encode(),headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        with urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(r,timeout=20) as f:
            raw=f.read(4*1024*1024+1)
            if len(raw)>4*1024*1024: raise ValueError('API response too large')
            return json.loads(raw)
def main():
    p=argparse.ArgumentParser(); p.add_argument('--url',default=os.getenv('MSH_URL','http://127.0.0.1:8770')); sub=p.add_subparsers(dest='cmd',required=True)
    sub.add_parser('scan'); sub.add_parser('services'); sub.add_parser('balance')
    a=sub.add_parser('start'); a.add_argument('request'); a.add_argument('service'); a.add_argument('platform',choices=['ios','android','cross']); a.add_argument('--app'); a.add_argument('--os',default=''); a.add_argument('--model',default=''); a.add_argument('--method',default='')
    a=sub.add_parser('finish'); a.add_argument('op'); a.add_argument('status',choices=['succeeded','failed','cancelled']); a.add_argument('--verified',action='store_true'); a.add_argument('--reason')
    a=p.parse_args()
    if a.cmd=='scan': result={'ios':scan_ios(),'android':scan_android()}
    else:
        c=Client(a.url,os.getenv('MSH_TOKEN',''))
        if a.cmd in ('services','balance'): result=c.req('/v1/'+a.cmd)
        else: result=c.req('/v1/operations/'+a.cmd,{k:v for k,v in vars(a).items() if k not in ('cmd','url')})
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__': main()
