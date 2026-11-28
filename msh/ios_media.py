"""Read-only DCIM access via the installed libimobiledevice AFC API."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import ctypes as C
import hashlib
import os
import re
import shutil
import tempfile
import unicodedata

from .ios import IDENTIFIER
from .batch import Job, MAX_FILES, MAX_DIRECTORIES, MAX_DEPTH, RESERVE_BYTES
from .android import file_hash

LIB = "/opt/homebrew/lib/libimobiledevice-1.0.dylib"
MEDIA = {".jpg",".jpeg",".heic",".heif",".png",".gif",".tiff",".tif",".dng",
         ".mov",".mp4",".m4v",".avi",".aae",".webp",".bmp",".avif",".3gp"}
CHUNK = 256 * 1024


class MediaError(RuntimeError):
    pass


def checked(path):
    if not isinstance(path,str) or len(path)>2048:
        raise MediaError("Invalid media path")
    p=PurePosixPath(path)
    if p.is_absolute() or p.as_posix()!=path or not p.parts or p.parts[0]!="DCIM" or len(p.parts)>MAX_DEPTH+1:
        raise MediaError("Invalid media path")
    for part in p.parts:
        if (part in (".","..") or part.endswith((" ",".")) or
            any(ord(c)<32 or c in '\\<>:"|?*' for c in part) or
            re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?",part,re.I)):
            raise MediaError("Invalid media name")
    return p


class AFC:
    """One selected USB device; deliberately bind no mutation functions."""
    def __init__(self, local_id, library=LIB):
        if not isinstance(local_id,str) or not IDENTIFIER.fullmatch(local_id) or local_id.startswith("-"):
            raise MediaError("Invalid device")
        self.local_id=local_id
        self.lib=C.CDLL(library)
        self.device=C.c_void_p()
        self.client=C.c_void_p()
        ptr=C.c_void_p; string=C.c_char_p; strings=C.POINTER(string)
        self._bind("idevice_new_with_options",[C.POINTER(ptr),string,C.c_int])
        self._bind("idevice_free",[ptr])
        self._bind("afc_client_start_service",[ptr,C.POINTER(ptr),string])
        self._bind("afc_client_free",[ptr])
        self._bind("afc_read_directory",[ptr,string,C.POINTER(strings)])
        self._bind("afc_get_file_info",[ptr,string,C.POINTER(strings)])
        self._bind("afc_dictionary_free",[strings])
        self._bind("afc_file_open",[ptr,string,C.c_int,C.POINTER(C.c_uint64)])
        self._bind("afc_file_read",[ptr,C.c_uint64,ptr,C.c_uint32,C.POINTER(C.c_uint32)])
        self._bind("afc_file_close",[ptr,C.c_uint64])

    def _bind(self,name,types):
        fn=getattr(self.lib,name)
        fn.argtypes=types
        fn.restype=C.c_int

    @staticmethod
    def require(code):
        if code!=0:
            raise MediaError("AFC operation failed")

    def __enter__(self):
        try:
            self.require(self.lib.idevice_new_with_options(C.byref(self.device),self.local_id.encode(),2))
            self.require(self.lib.afc_client_start_service(self.device,C.byref(self.client),b"MobileServiceHub"))
            return self
        except Exception:
            self.__exit__(None,None,None)
            raise

    def __exit__(self,*args):
        if self.client:
            self.lib.afc_client_free(self.client)
            self.client=C.c_void_p()
        if self.device:
            self.lib.idevice_free(self.device)
            self.device=C.c_void_p()

    def strings(self,fn,path):
        p=checked(path)
        values=C.POINTER(C.c_char_p)()
        code=fn(self.client,str(p).encode("utf-8"),C.byref(values))
        try:
            self.require(code)
            if not values:
                raise MediaError("Missing AFC response")
            output=[]
            for index in range(MAX_FILES+MAX_DIRECTORIES+3):
                value=values[index]
                if value is None:
                    return output
                output.append(value.decode("utf-8",errors="strict"))
            raise MediaError("AFC response limit")
        finally:
            if values:
                self.lib.afc_dictionary_free(values)

    def list(self,path):
        return self.strings(self.lib.afc_read_directory,path)

    def info(self,path):
        data=self.strings(self.lib.afc_get_file_info,path)
        if len(data)%2 or len(data)!=len(set(data[::2]))*2:
            raise MediaError("Invalid AFC metadata")
        return dict(zip(data[::2],data[1::2]))

    @contextmanager
    def reader(self,path):
        p=checked(path)
        handle=C.c_uint64()
        self.require(self.lib.afc_file_open(self.client,str(p).encode(),1,C.byref(handle)))
        buf=C.create_string_buffer(CHUNK)
        def read():
            count=C.c_uint32()
            code=self.lib.afc_file_read(self.client,handle,buf,CHUNK,C.byref(count))
            if code==14 and count.value==0:
                return b""
            self.require(code)
            if count.value>CHUNK:
                raise MediaError("Invalid AFC read size")
            return buf.raw[:count.value]
        try:
            yield read
        finally:
            self.lib.afc_file_close(self.client,handle)


@dataclass(frozen=True)
class MediaEntry:
    path: str
    size: int
    mtime: str | None


@dataclass(frozen=True)
class MediaOutcome:
    entry: MediaEntry
    status: str
    sha256: str = ""


@dataclass(frozen=True)
class MediaReport:
    root: str
    outcomes: tuple
    disconnected: bool = False

    @property
    def copied(self):
        return sum(o.status=="copied" for o in self.outcomes)


def entry_for(path,info):
    if info.get("st_ifmt")!="S_IFREG":
        raise MediaError("Not a regular media file")
    raw=info.get("st_size","")
    if not re.fullmatch(r"[0-9]{1,19}",raw) or int(raw)>2**63-1:
        raise MediaError("Invalid media size")
    mtime=info.get("st_mtime")
    return MediaEntry(path,int(raw),mtime if isinstance(mtime,str) and len(mtime)<=30 else None)


def inspect_path(afc,path):
    p=checked(path)
    for parent in reversed(p.parents):
        if parent!=PurePosixPath(".") and afc.info(str(parent)).get("st_ifmt")!="S_IFDIR":
            raise MediaError("Media directory changed")
    return afc.info(path)


def scan(afc, verify, *, owner_confirmed=False):
    if owner_confirmed is not True:
        raise MediaError("Consent required")
    stack=["DCIM"]
    dirs=set()
    entries=[]
    names={}
    while stack:
        verify()
        path=stack.pop()
        if path in dirs:
            raise MediaError("Duplicate directory")
        dirs.add(path)
        if len(dirs)>MAX_DIRECTORIES:
            raise MediaError("Folder limit exceeded")
        if inspect_path(afc,path).get("st_ifmt")!="S_IFDIR":
            raise MediaError("Media folder unavailable")
        children=afc.list(path)
        for name in children:
            if name in (".",".."):
                continue
            if not name or "/" in name or "\\" in name:
                raise MediaError("Invalid media name")
            child=str(checked(path+"/"+name))
            folded=unicodedata.normalize("NFC",child).casefold()
            if folded in names:
                raise MediaError("Conflicting media names")
            names[folded]=child
            if len(names)>MAX_FILES+MAX_DIRECTORIES:
                raise MediaError("Scan limit exceeded")
            info=afc.info(child)
            if info.get("st_ifmt")=="S_IFDIR":
                stack.append(child)
            elif info.get("st_ifmt")=="S_IFREG" and PurePosixPath(child).suffix.lower() in MEDIA:
                entries.append(entry_for(child,info))
                if len(entries)>MAX_FILES:
                    raise MediaError("File limit exceeded")
    verify()
    return tuple(sorted(entries,key=lambda e:e.path))


def stream_hash(afc,entry,out=None):
    count=0
    digest=hashlib.sha256()
    with afc.reader(entry.path) as read:
        while data:=read():
            count+=len(data)
            if count>entry.size:
                raise MediaError("Media changed")
            digest.update(data)
            if out is not None:
                out.write(data)
    if count!=entry.size:
        raise MediaError("Media changed")
    return digest.hexdigest()


def copy(afc,entries,directory,job,verify,*,owner_confirmed=False):
    if owner_confirmed is not True:
        raise MediaError("Consent required")
    if not entries or len(entries)>MAX_FILES:
        raise MediaError("Invalid selection")
    names=set()
    for e in entries:
        p=checked(e.path)
        key=unicodedata.normalize("NFC",str(p)).casefold()
        if key in names or p.suffix.lower() not in MEDIA or type(e.size) is not int or not 0<=e.size<=2**63-1:
            raise MediaError("Invalid selection")
        names.add(key)
    total=sum(e.size for e in entries)
    parent=Path(directory).expanduser().resolve(strict=True)
    if not parent.is_dir() or shutil.disk_usage(parent).free<total+RESERVE_BYTES:
        raise MediaError("Insufficient destination space")
    verify()
    if job.cancel.is_set():
        return MediaReport("",tuple(MediaOutcome(e,"pending") for e in entries))
    root=Path(tempfile.mkdtemp(prefix="MobileServiceHub-iOS-",dir=parent))
    outcomes=[]; copied=done=0; disconnected=False
    for e in entries:
        if disconnected or job.cancel.is_set():
            outcomes.append(MediaOutcome(e,"pending"))
            continue
        try:
            verify()
        except Exception:
            disconnected=True
            outcomes.append(MediaOutcome(e,"pending"))
            continue
        try:
            if shutil.disk_usage(root).free<e.size+RESERVE_BYTES:
                raise MediaError("Insufficient destination space")
            if entry_for(e.path,inspect_path(afc,e.path))!=e:
                raise MediaError("Media changed")
            dest=root/checked(e.path)
            dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            if dest.parent.resolve()!=dest.parent:
                raise MediaError("Unsafe destination")
            with tempfile.TemporaryDirectory(prefix=".msh-",dir=dest.parent) as tmp:
                staged=Path(tmp)/"media"
                with staged.open("xb") as out:
                    first=stream_hash(afc,e,out)
                verify()
                if file_hash(staged)!=first or stream_hash(afc,e)!=first:
                    raise MediaError("Checksum mismatch")
                if entry_for(e.path,inspect_path(afc,e.path))!=e:
                    raise MediaError("Media changed")
                verify()
                staged.chmod(0o600)
                os.link(staged,dest)
            outcomes.append(MediaOutcome(e,"copied",first))
            copied+=1; done+=e.size
        except (MediaError,OSError,UnicodeError):
            outcomes.append(MediaOutcome(e,"failed"))
        except Exception:
            disconnected=True
            outcomes.append(MediaOutcome(e,"failed"))
        job.emit(len(outcomes),len(entries),copied,done,total)
        try:
            verify()
        except Exception:
            disconnected=True
    return MediaReport(str(root),tuple(outcomes),disconnected)
