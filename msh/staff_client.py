"""Station provisioning and seller-only sign-in. No seller secret persisted."""
import argparse
import base64
import ctypes
import getpass
import json
import os
import stat
import time
import re
import ssl
import socket
from urllib.error import HTTPError,URLError
from pathlib import Path
from .client import Client
from .station_config import config_dir,atomic_text
from .staff import CODE
from .core import Denied

def dpapi(data,*,decrypt=False):
    """Windows user-scope protection; same OS account required to decrypt."""
    if os.name!="nt":raise ValueError("Windows DPAPI unavailable")
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[("size",wintypes.DWORD),("data",ctypes.POINTER(ctypes.c_ubyte))]
    buf=(ctypes.c_ubyte*len(data)).from_buffer_copy(data)
    src=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)))
    dest=Blob()
    dll=ctypes.WinDLL("crypt32",use_last_error=True)
    fn=dll.CryptUnprotectData if decrypt else dll.CryptProtectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    fn.restype=wintypes.BOOL
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dest)):
        raise OSError("Windows credential protection failed")
    try:
        if not 0<dest.size<=16384:raise ValueError("Invalid protected credential")
        return ctypes.string_at(dest.data,dest.size)
    finally:
        free=ctypes.WinDLL("kernel32",use_last_error=True).LocalFree
        free.argtypes=[ctypes.c_void_p];free.restype=ctypes.c_void_p
        free(dest.data)

def provision(root,url,token):
    c=Client(url,token)
    if len(token)<30 or token.startswith("staff_"):raise ValueError("Station token required")
    p=Path(root)/"station-credential.json"
    p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if p.parent.is_symlink() or p.is_symlink() or (os.name=="posix" and p.parent.stat().st_mode&0o077):
        raise ValueError("Private station directory required")
    if os.name=="nt":
        d={"url":c.url,"dpapi":base64.b64encode(dpapi(token.encode("ascii"))).decode("ascii")}
    elif os.name=="posix":d={"url":c.url,"token":token}
    else:raise ValueError("Unsupported credential storage")
    atomic_text(p,json.dumps(d))
    if os.name=="posix":p.chmod(0o600)

def configured(root):
    p=Path(root)/"station-credential.json"
    if not p.exists() and not p.is_symlink():return None
    if p.is_symlink() or not p.is_file() or (os.name=="posix" and p.stat().st_mode&0o077) or p.stat().st_size>32768 or p.parent.is_symlink():
        raise ValueError("Unsafe station credential")
    d=json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(d,dict):raise ValueError("Invalid provisioning")
    if os.name=="nt" and set(d)=={"url","dpapi"}:
        token=dpapi(base64.b64decode(d["dpapi"],validate=True),decrypt=True).decode("ascii")
    elif os.name=="posix" and set(d)=={"url","token"}:token=d["token"]
    else:raise ValueError("Invalid provisioning")
    c=Client(d["url"],token)
    if len(c.token)<30 or c.token.startswith("staff_"):raise ValueError("Invalid station credential")
    return c.url,c.token

def check_station(url,token,*,factory=Client):
    """No login, no writes; return bounded, safe diagnostics only."""
    try:
        c=factory(url,token)
        if not isinstance(token,str) or not 30<=len(token)<=200 or token.startswith("staff_"):raise ValueError("Station token required")
        r=c.req("/v2/station/check")
        if not isinstance(r,dict) or set(r)!={"schema","station_id","station","store","organization"} or type(r["schema"]) is not int or r["schema"]!=1 or not isinstance(r["station_id"],str) or not re.fullmatch(r"[a-f0-9]{32}",r["station_id"]):raise ValueError("Invalid station response")
        for k in ("station","store","organization"):
            if not isinstance(r[k],str) or not 0<len(r[k])<=100 or not r[k].isprintable():raise ValueError("Invalid station identity")
        return {"status":"authorized","identity":r}
    except HTTPError as e:
        status={401:"denied",403:"denied",404:"unsupported",429:"limited",503:"unavailable"}.get(e.code,"server_error")
        e.close();return {"status":status}
    except URLError as e:
        reason=e.reason
        return {"status":"tls_error" if isinstance(reason,ssl.SSLError) else "timeout" if isinstance(reason,(TimeoutError,socket.timeout)) else "unreachable"}
    except ssl.SSLError:return {"status":"tls_error"}
    except (TimeoutError,socket.timeout):return {"status":"timeout"}
    except OSError:return {"status":"unreachable"}
    except (ValueError,TypeError,KeyError):return {"status":"invalid"}

def login(url,station_token,code,*,factory=Client):
    if not isinstance(code,str) or not CODE.fullmatch(code):raise Denied("12-digit seller code required")
    c=factory(url,station_token)
    r=c.req("/v2/staff/login",{"code":code})
    if not isinstance(r,dict) or set(r)!={"session","employee_id","employee","station_id","station","store","organization","expires"} or not isinstance(r["session"],str) or not r["session"].startswith("staff_") or type(r["expires"]) is not int or r["expires"]<=int(time.time()):
        raise Denied("Seller session not confirmed")
    for key in ("employee_id","station_id","employee","station","store","organization"):
        if not isinstance(r[key],str) or not r[key] or len(r[key])>100 or not r[key].isprintable():raise Denied("Invalid seller session")
    return r

def main():
    p=argparse.ArgumentParser(description="One-time administrator station provisioning")
    p.add_argument("url")
    a=p.parse_args()
    token=getpass.getpass("Station token: ");r=check_station(a.url,token)
    if r["status"]!="authorized":raise SystemExit("Station check failed: "+r["status"])
    ident=r["identity"];print("Organization: "+ident["organization"]+" / Store: "+ident["store"]+" / Station: "+ident["station"])
    if input("Save this station credential? Type YES: ")!="YES":raise SystemExit("Not saved")
    provision(config_dir(),a.url,token)
    print("Station configured. Seller enters personal code only.")
if __name__=="__main__":main()
