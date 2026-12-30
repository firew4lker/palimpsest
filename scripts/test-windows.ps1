<#
.SYNOPSIS
    Try Palimpsest on Windows: set up Python, download the code, run the self-test and
    the test suite, and collect the results.

.DESCRIPTION
    For Windows 10 or 11, in Windows PowerShell 5.1 (built in) or PowerShell 7.
    Everything goes into one folder (default: %USERPROFILE%\palimpsest-test), so it is
    easy to remove: nothing is added to PATH or installed system-wide.

      1. Python 3.14.10 from python.org (unless Python 3.12 or newer is already there),
         installed for the current user into the test folder. Its digital signature is
         checked first.
      2. The code, as a zip of the GitHub repository (no git needed).
      3. qpdf, which the tests use to check saved files, from its GitHub releases.
      4. A virtual environment with Palimpsest and its dependencies (pip).
      5. palimpsest --version, --self-test, and the test suite (pytest).

    The results go into results-<date-time>\ and results-<date-time>.zip, ready to send.

    Expected on Windows: Palimpsest finds installed fonts with fontconfig (fc-match,
    fc-list), which Windows doesn't have. So the self-test's "installed fonts" and
    "fallback font" steps, and tests that need installed fonts, are expected to fail.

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
$PythonUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe"
$QpdfVersion = '12.4.4'
$QpdfUrl = "https://github.com/qpdf/qpdf/releases/download/v$QpdfVersion/qpdf-$QpdfVersion-msvc64.zip"

$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Downloads = Join-Path $Folder 'downloads'
$Results = Join-Path $Folder "results-$Stamp"
New-Item -ItemType Directory -Force -Path $Folder, $Downloads, $Results | Out-Null

# Python prints Greek and other non-ASCII text as UTF-8. PowerShell decodes what native
# programs print with [Console]::OutputEncoding, by default the console's old code page
# (e.g. 437 or 737), which garbles it ("ΑΒΓ" became "╬Σ╬Τ╬Υ"): make it UTF-8 too.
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

# ------------------------------------------------------------------ 1. Python
Step 'Python'
$python = Join-Path $Folder 'python\python.exe'
if (-not (Test-Path $python)) {
    $found = Find-Python
    if ($found) {
        Write-Host "    using the installed Python: $found"
        $python = $found
    } else {
        $installer = Get-File $PythonUrl "python-$PythonVersion-amd64.exe"
        $signature = Get-AuthenticodeSignature $installer
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
            throw "The Python installer's signature is not valid ($($signature.Status)). Delete $installer and try again."
        }
        Write-Host "    signature OK: $($signature.SignerCertificate.Subject)"
        Write-Host "    installing Python $PythonVersion into $Folder\python (current user only)"
        $target = Join-Path $Folder 'python'
        $process = Start-Process -FilePath $installer -Wait -PassThru -ArgumentList @(
            '/quiet', 'InstallAllUsers=0', 'PrependPath=0', 'Shortcuts=0',
            'Include_launcher=0', 'Include_test=0', 'Include_doc=0',
            "TargetDir=`"$target`"")
        if ($process.ExitCode -ne 0 -or -not (Test-Path $python)) {
            throw "The Python installer failed (exit code $($process.ExitCode))."
        }
    }
} else {
    Write-Host "    already installed: $python"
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
    "  --self-test: exit $selfTestExit  $((Get-Content (Join-Path $Results 'self-test.txt') | Select-Object -Last 1))"
)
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
Write-Host "Remove everything later with:  Remove-Item -Recurse -Force '$Folder'"

if ($Launch) {
    Step 'Opening Palimpsest'
    Start-Process -FilePath $venvPython -ArgumentList @('-m', 'palimpsest')
}
