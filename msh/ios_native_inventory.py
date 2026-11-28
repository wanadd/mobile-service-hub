"""Read-only, USB-only Installation Proxy lookup via open-source C libraries.

Called in a bounded subprocess; no browse-all, install or mutation API bound.
"""
import ctypes as C
import json
import plistlib
import subprocess
import sys
from pathlib import Path
from .ios import IDENTIFIER
from .ipa import BUNDLE,IPAError

LIB="/opt/homebrew/lib/libimobiledevice-1.0.dylib"
PLIST="/opt/homebrew/lib/libplist-2.0.dylib"
ATTRS=("CFBundleIdentifier","CFBundleShortVersionString","CFBundleVersion")

def decode(payload,bundle):
    if not isinstance(payload,dict) or set(payload)-{bundle}:
        raise IPAError("Unexpected native inventory")
    if bundle not in payload:return None
    row=payload[bundle]
    if not isinstance(row,dict) or row.get("CFBundleIdentifier")!=bundle:
        raise IPAError("Unexpected native identity")
    values=tuple(row.get(k) for k in ATTRS[1:])
    if not all(isinstance(x,str) and 0<len(x)<=200 and x.isprintable() for x in values):
        raise IPAError("Version unavailable")
    return values

def lookup(local_id,bundle):
    if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-") or not isinstance(bundle,str) or not BUNDLE.fullmatch(bundle):
        raise IPAError("Invalid native target")
    lib=C.CDLL(LIB);p=C.CDLL(PLIST)
    ptr=C.c_void_p;string=C.c_char_p
    def bind(obj,name,args,rest=C.c_int):
        fn=getattr(obj,name);fn.argtypes=args;fn.restype=rest;return fn
    new=bind(lib,"idevice_new_with_options",[C.POINTER(ptr),string,C.c_int])
    free=bind(lib,"idevice_free",[ptr])
    start=bind(lib,"instproxy_client_start_service",[ptr,C.POINTER(ptr),string])
    close=bind(lib,"instproxy_client_free",[ptr])
    query=bind(lib,"instproxy_lookup",[ptr,C.POINTER(string),ptr,C.POINTER(ptr)])
    nd=bind(p,"plist_new_dict",[],ptr)
    na=bind(p,"plist_new_array",[],ptr)
    ns=bind(p,"plist_new_string",[string],ptr)
    append=bind(p,"plist_array_append_item",[ptr,ptr])
    setitem=bind(p,"plist_dict_set_item",[ptr,string,ptr])
    pf=bind(p,"plist_free",[ptr],None)
    toxml=bind(p,"plist_to_xml",[ptr,C.POINTER(ptr),C.POINTER(C.c_uint32)])
    memfree=bind(p,"plist_mem_free",[ptr],None)
    def require(code):
        if code!=0:raise IPAError("Native inventory unavailable")
    dev=ptr();client=ptr();result=ptr();xml=ptr();length=C.c_uint32()
    options=None;array=None
    try:
        require(new(C.byref(dev),local_id.encode("ascii"),2))
        require(start(dev,C.byref(client),b"MobileServiceHub"))
        options=nd();array=na()
        if not options or not array:raise IPAError("Native options unavailable")
        for attr in ATTRS:
            node=ns(attr.encode("ascii"))
            if not node:raise IPAError("Native options unavailable")
            rc=append(array,node)
            if rc:pf(node);require(rc)
        require(setitem(options,b"ReturnAttributes",array));array=None
        ids=(string*2)(bundle.encode("ascii"),None)
        require(query(client,ids,options,C.byref(result)))
        if not result:raise IPAError("Missing native result")
        require(toxml(result,C.byref(xml),C.byref(length)))
        if not xml or not 0<length.value<=4*1024**2:raise IPAError("Native result size invalid")
        return decode(plistlib.loads(C.string_at(xml,length.value)),bundle)
    finally:
        if xml:memfree(xml)
        if result:pf(result)
        if array:pf(array)
        if options:pf(options)
        if client:close(client)
        if dev:free(dev)

def inventory(local_id,bundle,runner=subprocess.run):
    if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-") or not isinstance(bundle,str) or not BUNDLE.fullmatch(bundle):
        raise IPAError("Invalid native target")
    args=([sys.executable,"--native-inventory-worker"] if getattr(sys,"frozen",False) else
          [sys.executable,"-m","msh.ios_native_inventory"])+[local_id,bundle]
    try:
        r=runner(args,capture_output=True,timeout=30,check=False)
        if r.returncode or len(r.stdout)>4096:raise IPAError("Native inventory unavailable")
        data=json.loads(r.stdout)
        if data is None:return None
        if not isinstance(data,list) or len(data)!=2 or not all(isinstance(x,str) and 0<len(x)<=200 and x.isprintable() for x in data):
            raise IPAError("Unexpected native result")
        return tuple(data)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        raise IPAError("Native inventory unavailable") from None

def main(args=None):
    args=sys.argv[1:] if args is None else args
    if len(args)!=2:return 1
    try:
        print(json.dumps(lookup(*args)))
        return 0
    except Exception:
        print("Native inventory unavailable",file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())
