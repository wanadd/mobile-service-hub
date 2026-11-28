"""Station-local preferences. Station token is deliberately never persisted."""
from dataclasses import dataclass,asdict
from pathlib import Path
import json
import os
import tempfile
import re
import sys
import shutil
from .client import Client

@dataclass(frozen=True)
class Settings:
    mode: str="commercial"
    url: str="http://127.0.0.1:8770"

def config_dir():
    if sys.platform=="win32":
        base=os.getenv("LOCALAPPDATA")
        if not base: raise ValueError("LOCALAPPDATA missing")
        return Path(base)/"MobileServiceHub"
    return Path.home()/".mobile-service-hub"

def validate(mode,url):
    if mode not in ("commercial","standalone"):
        raise ValueError("Invalid station mode")
    if not isinstance(url,str) or len(url)>512:
        raise ValueError("Invalid server")
    c=Client(url,"validation-only")
    return Settings(mode,c.url)

def load(path):
    path=Path(path)
    if not path.exists():
        return Settings()
    if path.is_symlink() or not path.is_file() or path.stat().st_size>4096:
        raise ValueError("Invalid settings")
    d=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(d,dict) or set(d)!={"mode","url"}:
        raise ValueError("Invalid settings")
    return validate(d["mode"],d["url"])

def save(path,settings):
    settings=validate(settings.mode,settings.url)
    atomic_text(path,json.dumps(asdict(settings),ensure_ascii=False))

def atomic_text(path,value):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.is_symlink(): raise ValueError("Unsafe settings")
    with tempfile.TemporaryDirectory(prefix=".settings-",dir=path.parent) as tmp:
        t=Path(tmp)/"station.json"
        t.write_text(value,encoding="utf-8")
        t.chmod(0o600)
        os.replace(t,path)

TOOLS={"adb":"Android USB","apksigner":"APK signature","apkanalyzer":"APK metadata","scrcpy":"Android screen",
       "idevice_id":"iPhone USB","ideviceinfo":"iPhone properties","ideviceinstaller":"iPhone app inventory",
       "idevicebackup2":"iPhone backup","ffmpeg":"Video conversion","ffprobe":"Media validation"}

def diagnostics(finder=shutil.which,platform=sys.platform):
    return {"platform":platform,"tools":{name:bool(finder(name)) for name in TOOLS},
            "mac_only":["IPA signature/profile","AFC media export and verification","ImageIO JPEG conversion","AirDrop guidance"] if platform!="darwin" else []}
