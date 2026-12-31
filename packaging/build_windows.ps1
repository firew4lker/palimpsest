# Build the Windows app, which needs no Python, in two forms:
#   dist\Palimpsest-<version>-x86_64.exe  one file with everything inside
#   dist\Palimpsest\palimpsest.exe        a folder (starts faster; keep it together)
# First: .venv\Scripts\python -m pip install -e ".[package]"
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$staging = Join-Path $root 'build\dist'
$target = Join-Path $root 'dist\Palimpsest'

function Invoke-Python { & $python @args; if ($LASTEXITCODE) { throw "failed: $args" } }

New-Item -ItemType Directory -Force (Join-Path $root 'build'), (Join-Path $root 'dist') | Out-Null
Invoke-Python "$PSScriptRoot\make_ico.py" (Join-Path $root 'build\palimpsest.ico')
Invoke-Python -m PyInstaller --noconfirm --log-level WARN --distpath $staging `
    --workpath (Join-Path $root 'build\pyinstaller') "$PSScriptRoot\palimpsest.spec"
if (Test-Path $target) { Remove-Item -Recurse -Force $target }
Move-Item (Join-Path $staging 'palimpsest') $target
Copy-Item (Join-Path $root 'LICENSE') $target
$single = Get-ChildItem $staging -Filter 'Palimpsest-*-x86_64.exe' |
    Sort-Object LastWriteTime | Select-Object -Last 1
Move-Item -Force $single.FullName (Join-Path $root 'dist')
Write-Host "Built $target"
Write-Host "Built $(Join-Path $root "dist\$($single.Name)")"
