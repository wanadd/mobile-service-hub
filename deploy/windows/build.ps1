param([switch]$Installer,[switch]$InstallerSmoke,[string]$Python = "python",[string]$Wheelhouse = "")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location $Root
if ($env:OS -ne "Windows_NT") { throw "Build requires Windows x64." }
if ($InstallerSmoke -and (!$Installer -or $env:GITHUB_ACTIONS -ne "true" -or !$env:RUNNER_TEMP)) { throw "Installer smoke is limited to disposable GitHub Actions runners." }
function Invoke-Checked([string]$Exe,[string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Build step failed: $Exe ($LASTEXITCODE)" }
}
Invoke-Checked $Python @("-c","import sys,platform; assert sys.version_info[:2]==(3,12) and platform.machine().lower() in ('amd64','x86_64'), 'Python 3.12 x64 required'")
Invoke-Checked $Python @("-m","venv",".venv-win")
$Py = Join-Path $Root ".venv-win/Scripts/python.exe"
$PipArgs = @("-m","pip","install","--require-hashes","--only-binary=:all:","-r","deploy/windows/requirements-windows-x64.lock")
if ($Wheelhouse) {
    $Wheelhouse = (Resolve-Path $Wheelhouse).Path
    $PipArgs += @("--no-index","--find-links",$Wheelhouse)
}
Invoke-Checked $Py $PipArgs
Invoke-Checked $Py @("-m","pip","check")
$env:QT_QPA_PLATFORM = "offscreen"
$env:PYTHONFAULTHANDLER = "1"
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_distribution.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_windows_client.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_android_sources.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_apk_intake.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_apk_batch.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_fdroid_batch.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_popular_catalog.py","-v")
Invoke-Checked $Py @("-m","unittest","discover","-s","tests","-p","test_station_provisioning.py","-v")
$Version = (& $Py -c "from msh.release import VERSION; print(VERSION)").Trim()
if ($LASTEXITCODE -ne 0 -or $Version -notmatch '^\d+\.\d+\.\d+$') { throw "Version not found" }
$Common = @("-m","PyInstaller","--noconfirm","--clean","--onedir","--paths",$Root,"--name","MobileServiceHub","--workpath","build/windows","--specpath","build/windows","--add-data","$Root/catalog/android.json:catalog","--add-data","$Root/catalog/ios.json:catalog","--add-data","$Root/catalog/ios_packages.json:catalog","--add-data","$Root/catalog/rustore_sources.json:catalog","--add-data","$Root/catalog/popular.json:catalog")
$Entry = "$Root/deploy/windows/entry.py"
# Separate console and windowed distributions: do not overwrite the tested console build.
Invoke-Checked $Py ($Common + @("--distpath","dist/windows-console",$Entry))
$ConsoleExe = Join-Path $Root "dist/windows-console/MobileServiceHub/MobileServiceHub.exe"
Invoke-Checked $ConsoleExe @("--smoke-test")
Invoke-Checked $Py ($Common + @("--distpath","dist/windows","--windowed",$Entry))
$AppExe = Join-Path $Root "dist/windows/MobileServiceHub/MobileServiceHub.exe"
$ReportDir = Join-Path $Root "build/windows/acceptance"
New-Item -ItemType Directory -Force $ReportDir | Out-Null
$Report = Join-Path $ReportDir ("smoke-" + [guid]::NewGuid().ToString("N") + ".json")
# Windowed executable has no console. Wait and check the independent report.
$Process = Start-Process -FilePath $AppExe -ArgumentList @("--station-smoke-report", ('"' + $Report + '"')) -PassThru
if (!$Process.WaitForExit(120000)) { $Process.Kill(); throw "Frozen GUI smoke timed out" }
if ($Process.ExitCode -ne 0 -or !(Test-Path $Report)) { throw "Frozen GUI smoke failed" }
$Smoke = Get-Content $Report -Raw | ConvertFrom-Json
if (!$Smoke.qt -or !$Smoke.frozen -or !$Smoke.seller_provisioning -or $Smoke.dpapi -ne "roundtrip_passed" -or $Smoke.platform -ne "win32" -or $Smoke.version -ne $Version) { throw "Frozen GUI acceptance mismatch" }
Invoke-Checked $Py @("-c","import pefile,sys; p=pefile.PE(sys.argv[1],fast_load=True); assert p.FILE_HEADER.Machine==0x8664 and p.OPTIONAL_HEADER.Subsystem==2, 'Expected x64 GUI PE'",$AppExe)
if ($Installer) {
    $Compiler = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6/ISCC.exe"
    if (!(Test-Path $Compiler)) { throw "Install Inno Setup 6 from its official distribution." }
    Invoke-Checked $Compiler @("/DAppVersion=$Version","deploy/windows/installer.iss")
    $SetupExe = Join-Path $Root "dist/installer/MobileServiceHub-$Version-x64.exe"
    if (!(Test-Path $SetupExe)) { throw "Installer not produced" }
    Get-FileHash $SetupExe -Algorithm SHA256
    if ($InstallerSmoke) {
        $InstallDir = Join-Path $env:RUNNER_TEMP ("msh-installed-" + [guid]::NewGuid().ToString("N"))
        if (Test-Path $InstallDir) { throw "Smoke installation directory must not exist" }
        $Install = Start-Process -FilePath $SetupExe -ArgumentList @("/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/SP-","/DIR=`"$InstallDir`"","/NOICONS") -PassThru
        if (!$Install.WaitForExit(180000)) { $Install.Kill(); throw "Installer smoke timed out" }
        if ($Install.ExitCode -ne 0) { throw "Installer smoke failed" }
        $InstalledExe = Join-Path $InstallDir "MobileServiceHub.exe"
        $InstalledReport = Join-Path $ReportDir "installed-smoke.json"
        $Uninstaller = Join-Path $InstallDir "unins000.exe"
        if (!(Test-Path $InstalledExe) -or !(Test-Path $Uninstaller)) { throw "Installed binaries missing" }
        try {
            $P = Start-Process -FilePath $InstalledExe -ArgumentList @("--station-smoke-report", ('"' + $InstalledReport + '"')) -PassThru
            if (!$P.WaitForExit(120000)) { $P.Kill(); throw "Installed GUI smoke timed out" }
            if ($P.ExitCode -ne 0 -or !(Test-Path $InstalledReport)) { throw "Installed GUI smoke failed" }
            $InstalledSmoke = Get-Content $InstalledReport -Raw | ConvertFrom-Json
            if (!$InstalledSmoke.qt -or !$InstalledSmoke.frozen -or !$InstalledSmoke.seller_provisioning -or $InstalledSmoke.dpapi -ne "roundtrip_passed" -or $InstalledSmoke.version -ne $Version) { throw "Installed GUI acceptance mismatch" }
        } finally {
            $Remove = Start-Process -FilePath $Uninstaller -ArgumentList @("/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART") -PassThru
            if (!$Remove.WaitForExit(180000)) { $Remove.Kill(); throw "Uninstaller smoke timed out" }
            if ($Remove.ExitCode -ne 0 -or (Test-Path $InstalledExe)) { throw "Uninstaller smoke failed" }
        }
        [ordered]@{version=$Version;installed=$true;installed_gui=$true;uninstalled=$true;hardware_tested=$false} | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $ReportDir "installer-lifecycle.json")
    }
}
Write-Host "Native build and frozen GUI/DPAPI smoke passed. Hardware and production signatures still require acceptance."
