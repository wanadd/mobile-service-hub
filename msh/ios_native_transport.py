"""Internal USB transport for the already validated Ad Hoc executor.

Not a public installer; the isolated worker repeats the complete policy
and package preflight before calling this module. No Store metadata,
signing, upgrade, uninstall or alternate device access.
"""
import ctypes as C
import hashlib
import uuid
from pathlib import Path
from .ios_native_inventory import LIB
from .ipa import IPAError
from .ios import IDENTIFIER
from .ios_install_monitor import STAGING

CHUNK=256*1024

class NativeTransport:
    def __init__(self,local_id):
        if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
            raise IPAError("Invalid USB target")
        self.id=local_id
        self.progress=None
        self.lib=C.CDLL(LIB)
        ptr=C.c_void_p;s=C.c_char_p;h=C.c_uint64;n=C.c_uint32
        self.dev=ptr();self.afc=ptr();self.proxy=ptr()
        def bind(name,args):
            f=getattr(self.lib,name);f.argtypes=args;f.restype=C.c_int;return f
        self.new=bind("idevice_new_with_options",[C.POINTER(ptr),s,C.c_int])
        self.free=bind("idevice_free",[ptr])
        self.start_afc=bind("afc_client_start_service",[ptr,C.POINTER(ptr),s])
        self.close_afc=bind("afc_client_free",[ptr])
        self.start_proxy=bind("instproxy_client_start_service",[ptr,C.POINTER(ptr),s])
        self.close_proxy=bind("instproxy_client_free",[ptr])
        self.mkdir=bind("afc_make_directory",[ptr,s])
        self.open_file=bind("afc_file_open",[ptr,s,C.c_int,C.POINTER(h)])
        self.write_file=bind("afc_file_write",[ptr,h,ptr,n,C.POINTER(n)])
        self.read_file=bind("afc_file_read",[ptr,h,ptr,n,C.POINTER(n)])
        self.close_file=bind("afc_file_close",[ptr,h])
        self.remove=bind("afc_remove_path",[ptr,s])
        self.install_fn=bind("instproxy_install",[ptr,s,ptr,ptr,ptr])
    @staticmethod
    def require(rc):
        if rc!=0:raise IPAError("Native transport operation failed")
    def __enter__(self):
        try:
            self.require(self.new(C.byref(self.dev),self.id.encode("ascii"),2))
            self.require(self.start_afc(self.dev,C.byref(self.afc),b"MobileServiceHub"))
            self.require(self.start_proxy(self.dev,C.byref(self.proxy),b"MobileServiceHub"))
            return self
        except Exception:
            self.__exit__(None,None,None);raise
    def __exit__(self,*args):
        if self.proxy:self.close_proxy(self.proxy)
        if self.afc:self.close_afc(self.afc)
        if self.dev:self.free(self.dev)
    def create(self,remote):
        self.require(self.mkdir(self.afc,remote.encode("ascii")))
    def upload(self,local,remote):
        h=C.c_uint64()
        self.require(self.open_file(self.afc,remote.encode("ascii"),3,C.byref(h)))
        try:
            total=Path(local).stat().st_size
            done=0
            with Path(local).open("rb") as f:
                while chunk:=f.read(CHUNK):
                    buf=C.create_string_buffer(chunk,len(chunk))
                    offset=0
                    while offset<len(chunk):
                        written=C.c_uint32()
                        self.require(self.write_file(self.afc,h,C.byref(buf,offset),len(chunk)-offset,C.byref(written)))
                        if not 0<written.value<=len(chunk)-offset:raise IPAError("Invalid upload count")
                        offset+=written.value
                    done+=len(chunk)
                    if self.progress:self.progress("upload",done,total)
        finally:self.require(self.close_file(self.afc,h))
    def digest(self,remote,max_size):
        h=C.c_uint64()
        self.require(self.open_file(self.afc,remote.encode("ascii"),1,C.byref(h)))
        total=0;digest=hashlib.sha256();buf=C.create_string_buffer(CHUNK)
        try:
            while True:
                count=C.c_uint32()
                rc=self.read_file(self.afc,h,buf,CHUNK,C.byref(count))
                if rc==14 and count.value==0:break
                self.require(rc)
                if count.value>CHUNK:raise IPAError("Invalid read count")
                if not count.value:break
                total+=count.value
                if total>max_size:raise IPAError("Remote archive too large")
                digest.update(buf.raw[:count.value])
                if self.progress:self.progress("readback",total,max_size)
        finally:self.require(self.close_file(self.afc,h))
        return total,digest.hexdigest()
    def install(self,remote):
        # NULL callback uses synchronous mode. The exact post-inventory is
        # still required by the caller; return code alone is not success.
        self.require(self.install_fn(self.proxy,remote.encode("ascii"),None,None,None))
    def cleanup(self,path):
        # Only individual paths created by this trial; no recursive deletion.
        return self.remove(self.afc,path.encode("ascii"))==0

def transfer(staged,local_id,expected_sha256,verify,absent,*,factory=NativeTransport,progress=None,journal=None):
    """Internal transport, called only after full executor preflight.

    Leaves private staging on the device if the outcome is uncertain.
    No second install attempt.
    """
    staged=Path(staged)
    size=staged.stat().st_size
    remote="PublicStaging/msh-"+uuid.uuid4().hex
    filename=remote+"/package.ipa"
    def mark(state):
        if journal:journal(remote,local_id,expected_sha256,state)
    verify()
    if not absent():raise IPAError("Application already present")
    with factory(local_id) as t:
        mark("planned")
        t.create(remote)
        mark("created")
        if progress:
            t.progress=progress
            progress("upload",0,size)
        t.upload(staged,filename)
        if progress:progress("readback",0,size)
        if t.digest(filename,size)!=(size,expected_sha256):
            raise IPAError("Remote archive integrity mismatch")
        mark("verified_upload")
        verify()
        if not absent():raise IPAError("Application already present")
        verify()
        mark("install_requested")
        if progress:progress("install")
        t.install(filename)
        mark("install_returned")
        # Leave staging until post-install inventory; only cleanup on exact
        # postcondition is supported by the caller.
        return remote

def cleanup_verified(remote,local_id,digest,size,verify,present,*,factory=NativeTransport,journal=None,progress=None):
    """Only after exact install observation; recheck bytes and target.
    Never recursively delete or touch a directory from an external report.
    """
    if not isinstance(remote,str) or not STAGING.fullmatch(remote):
        raise IPAError("Invalid staging directory")
    def mark(state):
        if journal:journal(remote,local_id,digest,state)
    try:
        verify()
        if not present():return False
        if progress:progress("cleanup")
        with factory(local_id) as t:
            filename=remote+"/package.ipa"
            if t.digest(filename,size)!=(size,digest):
                mark("retained");return False
            verify()
            if not present():mark("retained");return False
            if not t.cleanup(filename) or not t.cleanup(remote):
                mark("retained");return False
        mark("cleaned");return True
    except Exception:
        try:mark("retained")
        except Exception:pass
        return False
