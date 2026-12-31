<#
.SYNOPSIS
    Try Palimpsest on Windows: set up Python, download the code, run the self-test and
    the test suite, and collect the results.

.DESCRIPTION
    For Windows 10 or 11, in Windows PowerShell 5.1 (built in) or PowerShell 7.
    Everything goes into one folder (default: %USERPROFILE%\palimpsest-test), so it is
    easy to remove: nothing is added to PATH, installed or registered.

      1. Python 3.14.10 from python.org's NuGet package (unless Python 3.12 or newer is
         already there): a plain zip unpacked into the test folder, with no installer and
         nothing registered in Windows. The digital signature of its python.exe is
         checked.
      2. The code, as a zip of the GitHub repository (no git needed).
      3. qpdf, which the tests use to check saved files, from its GitHub releases.
      4. A virtual environment with Palimpsest and its dependencies (pip).
      5. palimpsest --version and --self-test.
      6. Import-order checks: whether loading Qt after PyMuPDF, pikepdf, NumPy or
         onnxruntime crashes Python, and which C++ runtime DLLs are loaded. Each runs
         in its own process, so a crash ends only that check.
      7. The Palimpsest window is started and must still be open after 15 seconds; it
         is then closed. (It appears on screen briefly.)
      8. The test suite (pytest).

    The results go into results-<date-time>\ and results-<date-time>.zip, ready to send.

    Everything is expected to pass (a few tests that only make sense on Linux are
    skipped). Installed fonts are found without fontconfig (see core/windows_fonts.py).

.PARAMETER Folder
    Where to put everything. Default: %USERPROFILE%\palimpsest-test

.PARAMETER Branch
    The branch (or tag, e.g. v0.1.6) to test. Default: main

.PARAMETER Launch
    Also open the Palimpsest window at the end.

.PARAMETER SkipTests
    Only set up and run the self-test (the test suite takes a few minutes).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\test-windows.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\test-windows.ps1 -Branch v0.1.6 -Launch
#>
param(
    [string]$Folder = (Join-Path $env:USERPROFILE 'palimpsest-test'),
    [string]$Branch = 'main',
    [switch]$Launch,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'      # Invoke-WebRequest is far faster without it
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = 'firew4lker/palimpsest'
$PythonVersion = '3.14.10'
# python.org's own NuGet package: the full Python, as a zip (python.exe is in tools\).
$PythonUrl = "https://api.nuget.org/v3-flatcontainer/python/$PythonVersion/python.$PythonVersion.nupkg"
$QpdfVersion = '12.4.4'
$QpdfUrl = "https://github.com/qpdf/qpdf/releases/download/v$QpdfVersion/qpdf-$QpdfVersion-msvc64.zip"

$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Downloads = Join-Path $Folder 'downloads'
$Results = Join-Path $Folder "results-$Stamp"
New-Item -ItemType Directory -Force -Path $Folder, $Downloads, $Results | Out-Null

# Python prints Greek and other non-ASCII text as UTF-8. PowerShell decodes what native
# programs print with [Console]::OutputEncoding, by default the console's old code page
# (e.g. 437 or 737), which garbles Greek in the logs: make it UTF-8 too.
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$Utf8 = New-Object System.Text.UTF8Encoding $false
[Console]::OutputEncoding = $Utf8
$OutputEncoding = $Utf8

function Step([string]$text) {
    Write-Host ''
    Write-Host "==> $text" -ForegroundColor Cyan
}

function Get-File([string]$url, [string]$name) {
    $target = Join-Path $Downloads $name
    if (Test-Path $target) {
        Write-Host "    already downloaded: $name"
    } else {
        Write-Host "    downloading $url"
        Invoke-WebRequest -Uri $url -OutFile $target -UseBasicParsing
    }
    return $target
}

# Run a program, show its output and save it to a file in the results folder. Returns
# the exit code. (Native programs writing to stderr must not stop the script, so the
# error preference is relaxed while it runs.)
function Invoke-Logged([string]$logName, [string]$exe, [string[]]$arguments) {
    $log = Join-Path $Results $logName
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = & $exe @arguments 2>&1 | ForEach-Object { "$_" }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $saved
    }
    $lines | ForEach-Object { Write-Host "    $_" }
    $lines | Set-Content -Path $log -Encoding UTF8
    return $exitCode
}

# A Python 3.12+ already installed: the "py" launcher or python on PATH. Not the
# Microsoft Store placeholder, which only opens the Store.
function Find-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += , @('py', '-3')
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $candidates += , @('python')
    }
    foreach ($candidate in $candidates) {
        $exe = $candidate[0]
        $rest = @($candidate | Select-Object -Skip 1)
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $out = & $exe @rest -c 'import sys; print(sys.version_info >= (3, 12), sys.executable)' 2>$null
        $ErrorActionPreference = $saved
        if ($LASTEXITCODE -eq 0 -and "$out" -match '^True (.+)$') {
            $path = $Matches[1].Trim()
            if ($path -notmatch 'WindowsApps') {
                return $path
            }
        }
    }
    return $null
}

# Pythons registered in Windows (PEP 514: what the python.org installer records), as
# @{ Version; Exe } with Exe $null when its files are gone, e.g. a deleted folder.
function Get-RegisteredPython {
    foreach ($root in 'HKCU:', 'HKLM:') {
        $core = "$root\Software\Python\PythonCore"
        foreach ($key in Get-ChildItem $core -ErrorAction SilentlyContinue) {
            $install = Get-ItemProperty "$($key.PSPath)\InstallPath" -ErrorAction SilentlyContinue
            if (-not $install) { continue }
            $exe = $install.ExecutablePath
            if (-not $exe -and $install.'(default)') { $exe = Join-Path $install.'(default)' 'python.exe' }
            [pscustomobject]@{
                Version = $key.PSChildName
                Exe     = $(if ($exe -and (Test-Path $exe)) { $exe } else { $null })
            }
        }
    }
}

# ------------------------------------------------------------------ 1. Python
Step 'Python'
$python = Join-Path $Folder 'python\tools\python.exe'
if (-not (Test-Path $python)) {
    $found = Find-Python
    if (-not $found) {
        # Registered, but neither on PATH nor via the py launcher.
        $found = Get-RegisteredPython | Where-Object { $_.Exe -and $_.Version -match '^3\.(1[2-9]|[2-9]\d)' } |
            Sort-Object { [version]($_.Version -replace '[^\d.]', '') } -Descending |
            Select-Object -First 1 -ExpandProperty Exe
    }
    if ($found) {
        Write-Host "    using the installed Python: $found"
        $python = $found
    } else {
        # (.zip: Expand-Archive in Windows PowerShell 5.1 opens nothing else.)
        $package = Get-File $PythonUrl "python-$PythonVersion-nuget.zip"
        $target = Join-Path $Folder 'python'
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
        Write-Host "    unpacking Python $PythonVersion into $target"
        Expand-Archive -Path $package -DestinationPath $target
        if (-not (Test-Path $python)) {
            throw "python.exe is not in the downloaded package. Delete $package and try again."
        }
        $signature = Get-AuthenticodeSignature $python
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
            Remove-Item -Recurse -Force $target
            throw "python.exe's signature is not valid ($($signature.Status)). Delete $package and try again."
        }
        Write-Host "    signature OK: $($signature.SignerCertificate.Subject)"
    }
} else {
    Write-Host "    already unpacked: $python"
}

# ------------------------------------------------------------------ 2. The code
Step "Palimpsest ($Branch) from GitHub"
$zip = Join-Path $Downloads "palimpsest-$Stamp.zip"
$url = "https://github.com/$Repo/archive/$Branch.zip"
Write-Host "    downloading $url"
Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
$source = Join-Path $Folder 'source'
if (Test-Path $source) { Remove-Item -Recurse -Force $source }
Expand-Archive -Path $zip -DestinationPath $source
$code = (Get-ChildItem -Directory $source | Select-Object -First 1).FullName
Write-Host "    unpacked into $code"

# ------------------------------------------------------------------ 3. qpdf
Step "qpdf $QpdfVersion (used by the tests)"
$qpdfDir = Join-Path $Folder "qpdf-$QpdfVersion"
if (-not (Test-Path $qpdfDir)) {
    $qpdfZip = Get-File $QpdfUrl "qpdf-$QpdfVersion-msvc64.zip"
    Expand-Archive -Path $qpdfZip -DestinationPath $qpdfDir
}
$qpdfExe = Get-ChildItem -Path $qpdfDir -Recurse -Filter 'qpdf.exe' | Select-Object -First 1
if ($qpdfExe) {
    $env:PATH = "$($qpdfExe.DirectoryName);$env:PATH"      # this session only
    Write-Host "    $($qpdfExe.FullName)"
} else {
    Write-Warning 'qpdf.exe not found in the download; tests that need it will fail.'
}

# ------------------------------------------------------------------ 4. Environment
Step 'Virtual environment and dependencies'
$venv = Join-Path $Folder 'venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
if (Test-Path $venvPython) {
    # A venv only points to its Python: if that one is gone (or different), start afresh.
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $base = & $venvPython -c 'import sys; print(sys._base_executable)' 2>$null
    $works = $LASTEXITCODE -eq 0
    $ErrorActionPreference = $saved
    if (-not $works -or ((Resolve-Path $python).Path -ne "$base".Trim())) {
        Write-Host "    the existing environment uses another Python: making it again"
        Remove-Item -Recurse -Force $venv
    }
}
if (-not (Test-Path $venvPython)) {
    $exit = Invoke-Logged 'venv.txt' $python @('-m', 'venv', $venv)
    if ($exit -ne 0) { throw 'Creating the virtual environment failed (see venv.txt).' }
}
$exit = Invoke-Logged 'pip-upgrade.txt' $venvPython @('-m', 'pip', 'install', '--upgrade', 'pip')
$exit = Invoke-Logged 'pip-install.txt' $venvPython @('-m', 'pip', 'install', '-e', "$code[dev]")
if ($exit -ne 0) { throw 'Installing Palimpsest failed (see pip-install.txt).' }

$os = Get-CimInstance Win32_OperatingSystem
@(
    "Date:     $(Get-Date -Format s)",
    "Windows:  $($os.Caption) $($os.Version) ($($os.OSArchitecture))",
    "Branch:   $Branch",
    "Python:   $(& $venvPython -c 'import sys; print(sys.version)')",
    "qpdf:     $(if ($qpdfExe) { & $qpdfExe.FullName --version | Select-Object -First 1 } else { 'missing' })",
    "fc-list:  $(if (Get-Command fc-list -ErrorAction SilentlyContinue) { 'found' } else { 'not found (expected on Windows)' })",
    '',
    'Packages:'
) + (& $venvPython -m pip freeze) | Set-Content -Path (Join-Path $Results 'environment.txt') -Encoding UTF8

# ------------------------------------------------------------------ 5. Tests
Step 'palimpsest --version'
$versionExit = Invoke-Logged 'version.txt' $venvPython @('-m', 'palimpsest', '--version')

Step 'palimpsest --self-test'
$selfTestExit = Invoke-Logged 'self-test.txt' $venvPython @('-m', 'palimpsest', '--self-test')

# ------------------------------------------------------------------ 6. Import order
# The test suite crashed (access violation) at its first Qt import, after PyMuPDF and
# pikepdf were loaded; the app imports Qt first. Find out whether the order matters,
# and which library brings the C++ runtime that Qt then uses.
Step 'Import-order checks (each in its own process)'
$diagDir = Join-Path $Folder 'diagnostics'
New-Item -ItemType Directory -Force -Path $diagDir | Out-Null

# Prints the C++ runtime DLLs this process has loaded, with their versions.
$runtimes = @'
import ctypes, ctypes.wintypes as w, os, psutil
size = ctypes.c_uint()
for m in psutil.Process().memory_maps():
    name = os.path.basename(m.path).lower()
    if name.startswith(("msvcp140", "vcruntime140", "concrt140")):
        n = ctypes.windll.version.GetFileVersionInfoSizeW(m.path, None)
        buf = ctypes.create_string_buffer(n)
        ctypes.windll.version.GetFileVersionInfoW(m.path, 0, n, buf)
        p = ctypes.c_void_p()
        ctypes.windll.version.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(size))
        ms, ls = ctypes.cast(p, ctypes.POINTER(w.DWORD * 4)).contents[2:4]
        print(f"    loaded {m.path}  {ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}")
'@

$checks = [ordered]@{
    'Qt alone'                 = 'from PySide6 import QtCore, QtWidgets'
    'Qt, then PyMuPDF'         = 'from PySide6 import QtCore, QtWidgets; import pymupdf'
    'PyMuPDF, then Qt'         = 'import pymupdf; from PySide6 import QtCore, QtWidgets'
    'pikepdf, then Qt'         = 'import pikepdf; from PySide6 import QtCore, QtWidgets'
    'NumPy, then Qt'           = 'import numpy; from PySide6 import QtCore, QtWidgets'
    'onnxruntime, then Qt'     = 'import onnxruntime; from PySide6 import QtCore, QtWidgets'
    'PyMuPDF + pikepdf, then a Qt window' = @'
import os; os.environ["QT_QPA_PLATFORM"] = "offscreen"
import pymupdf, pikepdf
from PySide6.QtWidgets import QApplication, QLabel
app = QApplication([]); label = QLabel("x"); label.show(); app.processEvents()
'@
}
$importLines = @()
$diagLog = @()
$index = 0
foreach ($name in $checks.Keys) {
    $index++
    $file = Join-Path $diagDir "check$index.py"
    ($checks[$name] + "`nprint('import ok')`n" + $runtimes) | Set-Content -Path $file -Encoding UTF8
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $output = & $venvPython $file 2>&1 | ForEach-Object { "$_" }
    $exit = $LASTEXITCODE
    $ErrorActionPreference = $saved
    $verdict = switch ($exit) {
        0 { 'ok' }
        -1073741819 { 'CRASHED (access violation)' }
        default { "FAILED (exit $exit)" }
    }
    $line = '  {0,-38} {1}' -f $name, $verdict
    Write-Host $line
    $importLines += $line
    $diagLog += "== ${name}: $verdict", ($checks[$name] -split "`n" | ForEach-Object { "   > $_" })
    $diagLog += ($output | Where-Object { $_ -notmatch 'RemoteException' })
    $diagLog += ''
}
$diagLog | Set-Content -Path (Join-Path $Results 'import-order.txt') -Encoding UTF8

# ------------------------------------------------------------------ 7. The window
Step 'The Palimpsest window (must still be open after 15 seconds)'
$windowOut = Join-Path $Results 'window-stdout.txt'
$windowErr = Join-Path $Results 'window-stderr.txt'
$app = Start-Process -FilePath $venvPython -ArgumentList @('-m', 'palimpsest') -PassThru `
    -RedirectStandardOutput $windowOut -RedirectStandardError $windowErr
Start-Sleep -Seconds 15
if ($app.HasExited) {
    $windowExit = $app.ExitCode
    $windowLine = if ($windowExit -eq -1073741819) { 'CRASHED (access violation)' } else { "CLOSED by itself (exit $windowExit)" }
} else {
    $windowLine = 'ok (still open after 15 s)'
    Stop-Process -Id $app.Id -Force
}
Write-Host "    $windowLine"
Get-Content $windowErr -ErrorAction SilentlyContinue | Select-Object -First 20 | ForEach-Object { Write-Host "    $_" }

$pytestExit = $null
if (-not $SkipTests) {
    Step 'Test suite (pytest; a few minutes)'
    $env:QT_QPA_PLATFORM = 'offscreen'
    Push-Location $code
    try {
        $pytestExit = Invoke-Logged 'pytest.txt' $venvPython @(
            '-m', 'pytest', '-q', '-rfE', '-p', 'no:cacheprovider',
            "--junitxml=$(Join-Path $Results 'pytest.xml')")
    } finally {
        Pop-Location
        Remove-Item Env:QT_QPA_PLATFORM
    }
}

# ------------------------------------------------------------------ Summary
$summary = @(
    'Palimpsest on Windows: summary',
    "  --version:   exit $versionExit  $((Get-Content (Join-Path $Results 'version.txt') | Select-Object -First 1))",
    "  --self-test: exit $selfTestExit  $((Get-Content (Join-Path $Results 'self-test.txt') | Select-Object -Last 1))",
    "  window:      $windowLine",
    '  import order (details in import-order.txt):'
) + $importLines
if ($null -ne $pytestExit) {
    $last = Get-Content (Join-Path $Results 'pytest.txt') | Where-Object { $_ -match '(passed|failed|error)' } |
        Select-Object -Last 1
    $summary += "  pytest:      exit $pytestExit  $last"
}
$summary | Set-Content -Path (Join-Path $Results 'summary.txt') -Encoding UTF8

$resultsZip = "$Results.zip"
Compress-Archive -Path (Join-Path $Results '*') -DestinationPath $resultsZip -Force

Step 'Done'
$summary | ForEach-Object { Write-Host $_ }
Write-Host ''
Write-Host "Results: $Results"
Write-Host "Zipped:  $resultsZip  (send this file)"
Write-Host "Remove everything later with:"
Write-Host "    Remove-Item -Recurse -Force '$Folder'"

if ($Launch) {
    Step 'Opening Palimpsest'
    Start-Process -FilePath $venvPython -ArgumentList @('-m', 'palimpsest')
}
