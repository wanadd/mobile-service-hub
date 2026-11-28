"""Local format guidance and opt-in conversion of selected media copies."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import shutil
import stat
import subprocess
import tempfile

from .android import file_hash
from .import_batch import file_snapshot, ImportEntry, stage_file

IMAGES={".jpg",".jpeg",".png",".heic",".heif",".webp",".tiff",".tif",".bmp"}
VIDEOS={".mov",".mp4",".m4v",".avi",".mkv",".webm",".3gp"}
DEMUX={".mov":"mov",".mp4":"mov",".m4v":"mov",".3gp":"mov",".avi":"avi",".mkv":"matroska",".webm":"matroska"}
MAX_SIZE=512*1024**2

@dataclass(frozen=True)
class FormatInfo:
    kind: str
    status: str
    guidance: str

def classify(path,target):
    if target not in ("ios","android"):
        raise ValueError("Invalid platform")
    ext=Path(path).suffix.lower()
    if ext in (".jpg",".jpeg",".png"):
        return FormatInfo("image","common","Обычно поддерживается; содержимое и размеры ещё не проверены.")
    if ext in IMAGES or ext==".dng":
        return FormatInfo("image","review","Поддержка зависит от устройства и приложения. Можно сохранить оригинал; JPEG-копия может потерять качество, HDR или прозрачность.")
    if ext in VIDEOS:
        return FormatInfo("video","review","Расширение не определяет кодек. Для совместимости проверьте видео и при необходимости создайте MP4 H.264/AAC.")
    if ext==".aae":
        return FormatInfo("sidecar","review","Файл правок Apple; не является самостоятельной фотографией.")
    if ext==".vcf":
        return FormatInfo("contacts","guided","Используйте отдельный мастер контактов.")
    return FormatInfo("other","unknown","Совместимость не подтверждена.")

@dataclass(frozen=True)
class Conversion:
    source: str
    destination: str
    sha256: str
    size: int
    kind: str

def run(args,timeout=180):
    p=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout,check=False)
    if p.returncode or len(p.stdout)>1024*1024:
        raise ValueError("Conversion or validation failed")
    return p.stdout

def convert(source,destination,*,owner_confirmed=False,runner=run):
    if owner_confirmed is not True:
        raise ValueError("Consent required")
    src=Path(source).expanduser()
    if src.is_symlink():
        raise ValueError("Symbolic link")
    ext=src.suffix.lower()
    kind="image" if ext in IMAGES else "video" if ext in VIDEOS else None
    if kind is None:
        raise ValueError("Unsupported conversion")
    dst=Path(destination).expanduser()
    expected_ext=".jpg" if kind=="image" else ".mp4"
    if dst.suffix.lower()!=expected_ext or dst.exists() or dst.is_symlink():
        raise ValueError("Choose a new output file")
    parent=dst.parent.resolve(strict=True)
    dst=parent/dst.name
    if not stat.S_ISREG(src.stat().st_mode) or not 0<src.stat().st_size<=MAX_SIZE:
        raise ValueError("Source size limit")
    if shutil.disk_usage(parent).free<MAX_SIZE*3:
        raise ValueError("Not enough destination space")
    size,digest=file_snapshot(src)
    if not 0<size<=MAX_SIZE:
        raise ValueError("Source size limit")
    with tempfile.TemporaryDirectory(prefix=".msh-format-",dir=parent) as tmp:
        staged=Path(tmp)/("source"+ext)
        stage_file(ImportEntry(str(src),src.name,size,digest),staged)
        output=Path(tmp)/("converted"+expected_ext)
        if kind=="image":
            # sips on macOS reads HEIC through system ImageIO.
            runner(["/usr/bin/sips","-s","format","jpeg",str(staged),"--out",str(output)])
        else:
            runner(["ffmpeg","-nostdin","-v","error","-n","-protocol_whitelist","file",
                    "-f",DEMUX[ext],"-i",str(staged),"-map","0:v:0","-map","0:a:0?","-map_metadata","-1",
                    "-map_chapters","-1","-c:v","libx264","-pix_fmt","yuv420p",
                    "-vf","scale=trunc(iw/2)*2:trunc(ih/2)*2","-c:a","aac","-movflags","+faststart",
                    "-fs",str(MAX_SIZE),str(output)])
        if not output.is_file() or not 0<output.stat().st_size<MAX_SIZE:
            raise ValueError("Output size limit")
        probe=json.loads(runner(["ffprobe","-v","error","-protocol_whitelist","file","-show_streams","-show_format","-of","json",str(output)]))
        streams=probe.get("streams",[])
        videos=[s for s in streams if s.get("codec_type")=="video"]
        if len(videos)!=1 or videos[0].get("codec_name")!=("mjpeg" if kind=="image" else "h264"):
            raise ValueError("Unexpected output codec")
        if kind=="video":
            if any(s.get("codec_type")=="audio" and s.get("codec_name")!="aac" for s in streams):
                raise ValueError("Unexpected audio codec")
            # Reject a substantially shortened output; this is not frame-level validation.
            before=json.loads(runner(["ffprobe","-v","error","-protocol_whitelist","file","-f",DEMUX[ext],"-show_format","-of","json",str(staged)]))
            duration=float(before["format"]["duration"])
            converted=float(probe["format"]["duration"])
            if not 0<duration or not 0<converted or abs(duration-converted)>max(0.5,duration*0.01):
                raise ValueError("Output duration mismatch")
        runner(["ffmpeg","-nostdin","-v","error","-xerror","-protocol_whitelist","file","-i",str(output),"-f","null","-"])
        if file_snapshot(src)!=(size,digest):
            raise ValueError("Source changed")
        output.chmod(0o600)
        checksum=file_hash(output)
        out_size=output.stat().st_size
        os.link(output,dst)
    return Conversion(str(src),str(dst),checksum,out_size,kind)
