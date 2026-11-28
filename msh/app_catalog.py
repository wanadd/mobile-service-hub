"""Administrator-curated local APK catalog; no downloads or billing."""
from dataclasses import dataclass
from pathlib import Path
import json
import shutil
import tempfile
from .android import AndroidError, PACKAGE, SHA256, file_hash

MAX_APPS = 500
CATALOG_PATH = Path(__file__).resolve().parent.parent / "catalog" / "android.json"


@dataclass(frozen=True)
class App:
    name: str
    package: str
    version: int
    apk: str
    sha256: str
    source: str


@dataclass(frozen=True)
class Check:
    app: App
    status: str
    min_sdk: int = 0


@dataclass(frozen=True)
class Report:
    outcomes: tuple
    disconnected: bool = False

    @property
    def installed(self):
        return sum(x.status == "installed" for x in self.outcomes)


def load_catalog(path):
    path = Path(path)
    if path.stat().st_size > 1024 * 1024:
        raise AndroidError("Catalog too large")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("apps"), list) or len(data["apps"]) > MAX_APPS:
        raise AndroidError("Invalid catalog")
    root = path.resolve().parent
    apps, packages = [], set()
    for row in data["apps"]:
        if not isinstance(row, dict) or row.get("approved") is not True:
            raise AndroidError("Catalog entries require administrator approval")
        name, package, version, apk, digest, source = (row.get(k) for k in ("name","package","version","apk","sha256","source"))
        if not all(isinstance(x,str) and x.strip() and len(x)<=1024 for x in (name,package,apk,digest,source)):
            raise AndroidError("Invalid catalog entry")
        if not PACKAGE.fullmatch(package) or not SHA256.fullmatch(digest) or type(version) is not int or version < 0 or package in packages:
            raise AndroidError("Invalid or duplicate package")
        relative = Path(apk)
        candidate = root / relative
        if relative.is_absolute() or ".." in relative.parts or candidate.suffix.lower() != ".apk" or not candidate.resolve().is_relative_to(root) or candidate.resolve() != candidate:
            raise AndroidError("Invalid APK path")
        packages.add(package)
        apps.append(App(name,package,version,str(candidate),digest.lower(),source))
    return tuple(apps)


def inspect(device, app, sdk):
    source = Path(app.apk)
    try:
        if source.is_symlink() or not source.is_file():
            return Check(app,"missing")
        with tempfile.TemporaryDirectory(prefix="msh-apk-check-") as temp:
            staged = Path(temp)/"package.apk"
            shutil.copyfile(source,staged)
            if file_hash(staged) != app.sha256:
                return Check(app,"hash")
            device.run(["apksigner","verify",str(staged)],timeout=60)
            def field(name):
                return device.run(["apkanalyzer","manifest",name,str(staged)],timeout=60)
            package, version, minimum = field("application-id"),field("version-code"),field("min-sdk")
            if package != app.package or not version.isdecimal() or int(version)!=app.version or not minimum.isdecimal():
                return Check(app,"metadata")
            minimum = int(minimum)
            return Check(app,"ready" if minimum<=sdk else "incompatible",minimum)
    except (AndroidError,OSError):
        return Check(app,"invalid")


def preflight(device, apps, verify):
    verify()
    sdk = device.info().get("sdk","")
    if not sdk.isdecimal():
        raise AndroidError("Android version unknown")
    installed = device.packages()
    result=[]
    for app in apps:
        verify()
        result.append(Check(app,"existing") if app.package in installed else inspect(device,app,int(sdk)))
    verify()
    return tuple(result)


def approved_selection(apps):
    current = set(load_catalog(CATALOG_PATH))
    if not apps or len(apps) > MAX_APPS or any(a not in current for a in apps):
        raise AndroidError("Catalog selection no longer approved")


def install_batch(device, apps, job, verify, *, owner_confirmed=False):
    if owner_confirmed is not True:
        raise AndroidError("Owner consent required")
    if not apps or len(apps)>MAX_APPS or len({a.package for a in apps})!=len(apps):
        raise AndroidError("Invalid selection")
    outcomes=[]
    disconnected=False
    for app in apps:
        if disconnected or job.cancel.is_set():
            outcomes.append(Check(app,"pending"))
            continue
        try:
            check=preflight(device,(app,),verify)[0]
            if check.status!="ready":
                outcomes.append(check)
            else:
                try:
                    result=device.install(app.apk,app.sha256,owner_confirmed=True,
                        expected_package=app.package,expected_version=app.version,before_install=verify)
                    ok=(result.get("installation_verified") is True and result.get("package")==app.package
                        and result.get("version_code")==app.version)
                    outcomes.append(Check(app,"installed" if ok else "uncertain"))
                except (AndroidError,OSError):
                    # A failed or timed-out command may have committed. Never auto retry.
                    outcomes.append(Check(app,"uncertain"))
            verify()
        except Exception:
            disconnected=True
            if not outcomes or outcomes[-1].app!=app:
                outcomes.append(Check(app,"uncertain"))
        job.emit(len(outcomes),len(apps),sum(x.status=="installed" for x in outcomes),0,0)
    return Report(tuple(outcomes),disconnected)
