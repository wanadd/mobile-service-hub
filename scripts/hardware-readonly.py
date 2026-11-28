"""Non-personal USB and tool smoke check. No device writes, inventory or media reads."""
import json
import shutil
from msh.connection import APPLE,probe
from msh.android import Android
from msh.ios import IOS

def main():
    result={"tools":{n:bool(shutil.which(n)) for n in ("adb","idevice_id","ideviceinfo","idevicebackup2","ideviceinstaller","ffmpeg","ffprobe","sips")},"devices":{}}
    for brand in ("Samsung",APPLE):
        status=probe(brand)
        entry={"status":status.code}
        if status.code=="ready":
            try:
                if brand==APPLE:
                    d=IOS(status.local_id)
                    entry.update(model=d.key("ProductType",required=True),os=d.key("ProductVersion",required=True))
                else:
                    d=Android(status.local_id).info()
                    entry.update(model=d["model"],os=d["os"],sdk=d["sdk"])
            except Exception:
                entry["status"]="metadata_unavailable"
            fresh=probe(brand)
            if fresh.code!="ready" or fresh.local_id!=status.local_id:
                entry={"status":"connection_changed"}
        result["devices"]["ios" if brand==APPLE else "android"]=entry
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=="__main__":
    main()
