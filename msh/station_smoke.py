"""Frozen desktop smoke: no real credentials, network calls or device writes."""
import json
import os
import platform
import sys
import tempfile
from pathlib import Path

def run(report):
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    from PySide6.QtWidgets import QApplication
    from .launcher import Setup
    from .connection_wizard import ConnectionWizard
    from .staff_client import provision,configured
    from .ios_catalog import load as load_ios
    from .app_catalog import load_catalog,CATALOG_PATH
    from .ios_install import load_packages
    from .release import VERSION
    from .popular_catalog import load as load_popular
    app=QApplication.instance() or QApplication(["msh-smoke"])
    result={"version":VERSION,"platform":sys.platform,"architecture":platform.machine(),"frozen":bool(getattr(sys,"frozen",False)),
            "qt":False,"seller_provisioning":False,"dpapi":"not_applicable","ios_apps":len(load_ios()),
            "android_apps":len(load_catalog(CATALOG_PATH)),"ios_packages":len(load_packages()),"hardware_tested":False}
    with tempfile.TemporaryDirectory(prefix="msh-station-smoke-") as tmp:
        result["public_store_cards"]=len(load_popular())
        root=Path(tmp)
        root.chmod(0o700)
        token="synthetic-station-"+("a"*48)
        provision(root,"https://example.invalid",token)
        if configured(root)!=("https://example.invalid",token):raise RuntimeError("Provisioning roundtrip failed")
        if sys.platform=="win32":
            raw=(root/"station-credential.json").read_text()
            if token in raw or "dpapi" not in json.loads(raw):raise RuntimeError("DPAPI storage failed")
            result["dpapi"]="roundtrip_passed"
        setup=Setup(root,enable_updates=False)
        if setup.mode.currentData()!="commercial" or setup.mode.isEnabled() or setup.provisioned[1]!=token:
            raise RuntimeError("Provisioned station UI failed")
        result["seller_provisioning"]=True
        setup.close()
        # Construct the actual wizard without polling a connected device.
        previous={k:os.environ.pop(k,None) for k in ("MSH_BILLING_MODE","MSH_TOKEN")}
        try:
            w=ConnectionWizard(auto_poll=False)
            w.close()
        finally:
            for k,v in previous.items():
                if v is not None:os.environ[k]=v
        result["qt"]=True
    with Path(report).open("x",encoding="utf-8") as out:json.dump(result,out,indent=2)
    return result
