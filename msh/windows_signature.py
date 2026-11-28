"""Windows Authenticode trust plus an independently pinned signer certificate.

No execution, no certificate import, no trust-store modification.
"""
import os
import re
import sys
from pathlib import Path
from .windows_usb import invoke
from .release import ReleaseError

SCRIPT=r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$s=Get-AuthenticodeSignature -LiteralPath $env:MSH_VERIFY_FILE
$pin=''
if($null -ne $s.SignerCertificate){
    $h=[System.Security.Cryptography.SHA256]::Create()
    try {$pin=([BitConverter]::ToString($h.ComputeHash($s.SignerCertificate.RawData))).Replace('-','').ToLowerInvariant()} finally {$h.Dispose()}
}
[ordered]@{status=[string]$s.Status;signer_sha256=$pin}|ConvertTo-Json -Compress
"""

def verify(path,pin,*,platform=sys.platform,query=invoke):
    if platform!="win32" or not isinstance(pin,str) or not re.fullmatch(r"[a-f0-9]{64}",pin):
        raise ReleaseError("Windows signer trust not configured")
    p=Path(path).resolve(strict=True)
    if p.suffix.lower()!=".exe" or not p.is_file():raise ReleaseError("Installer required")
    env=dict(os.environ);env["MSH_VERIFY_FILE"]=str(p)
    try:r=query(SCRIPT,env=env,timeout=60)
    except Exception as exc:raise ReleaseError("Authenticode check unavailable") from exc
    if not isinstance(r,dict) or set(r)!={"status","signer_sha256"} or r["status"]!="Valid" or r["signer_sha256"]!=pin:
        raise ReleaseError("Installer publisher not verified")
    return True
