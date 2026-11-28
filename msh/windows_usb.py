"""Read-only Windows USB/PnP diagnostics. No driver installation or raw IDs.

PnP counts describe interfaces, not unique phones, owner consent, or
verified ADB/lockdown sessions. Run in a worker; failures remain unknown.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

APPLE_HELP="https://support.apple.com/en-us/108643"
ANDROID_HELP="https://developer.android.com/studio/run/oem-usb"
GOOGLE_HELP="https://developer.android.com/studio/run/win-usb"

SCRIPT=r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$apple=0; $appleProblem=0; $adb=0; $adbProblem=0
$rows=@(Get-CimInstance -ClassName Win32_PnPEntity -Filter "PNPDeviceID LIKE 'USB%'")
foreach($r in $rows) {
    if($r.Present -ne $true) { continue }
    $isApple=($r.PNPDeviceID -match '^USB\\VID_05AC&')
    $isAdb=(@($r.CompatibleID) -match '^USB\\Class_FF&SubClass_42&Prot_01$').Count -gt 0
    if($isApple) { $apple++; if($r.ConfigManagerErrorCode -ne 0){$appleProblem++} }
    if($isAdb) { $adb++; if($r.ConfigManagerErrorCode -ne 0){$adbProblem++} }
}
$s=Get-Service -Name 'Apple Mobile Device Service' -ErrorAction SilentlyContinue
$service=if($null -eq $s){'not_found'}elseif($s.Status -eq 'Running'){'running'}else{'not_running'}
[ordered]@{apple_interfaces=$apple;apple_problem=$appleProblem;adb_interfaces=$adb;adb_problem=$adbProblem;apple_service=$service}|ConvertTo-Json -Compress
"""
KEYS=("apple_interfaces","apple_problem","adb_interfaces","adb_problem","apple_service")

def powershell():
    # Never find PowerShell via a user-writable PATH or current directory.
    root=Path(os.environ.get("SystemRoot",r"C:\Windows"))
    if not root.is_absolute():raise ValueError("Invalid Windows system root")
    p=root/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    if not p.is_file():raise OSError("Windows PowerShell unavailable")
    return str(p)

def invoke(script,*,runner=subprocess.run,env=None,timeout=25):
    import base64
    encoded=base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result=runner([powershell(),"-NoLogo","-NoProfile","-NonInteractive","-EncodedCommand",encoded],
                  stdin=subprocess.DEVNULL,capture_output=True,timeout=timeout,check=True,
                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),env=env)
    if not isinstance(result.stdout,bytes) or len(result.stdout)>8192:raise ValueError("Invalid diagnostic output")
    return json.loads(result.stdout.decode("utf-8-sig"))

def validate(raw):
    if not isinstance(raw,dict) or set(raw)!=set(KEYS):raise ValueError("Invalid diagnostic fields")
    for key in KEYS[:-1]:
        if type(raw[key]) is not int or not 0<=raw[key]<=10000:raise ValueError("Invalid diagnostic count")
    if raw["apple_problem"]>raw["apple_interfaces"] or raw["adb_problem"]>raw["adb_interfaces"] or raw["apple_service"] not in ("running","not_running","not_found"):raise ValueError("Invalid diagnostic status")
    return {k:raw[k] for k in KEYS}

def scan(*,platform=sys.platform,query=invoke):
    if platform!="win32":return {"status":"unsupported"}
    try:return {"status":"observed",**validate(query(SCRIPT))}
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):return {"status":"unknown"}

def guidance(report):
    if report["status"]!="observed":return "USB-диагностика Windows не подтверждена. Проверьте диспетчер устройств; состояние драйвера неизвестно."
    return (f'Интерфейсы Apple USB: {report["apple_interfaces"]}; с ошибкой PnP: {report["apple_problem"]}. '
            f'Интерфейсы Android ADB: {report["adb_interfaces"]}; с ошибкой PnP: {report["adb_problem"]}.\n'
            'Служба Apple: '+{"running":"работает","not_running":"не запущена","not_found":"не обнаружена"}[report["apple_service"]]+
            '. Это признаки подключения, а не подтверждение готовности телефона. Устанавливайте только официальные драйверы.')
