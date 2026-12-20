param([string]$DistDirectory = 'dist')

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath 'engine\lpac.exe')) {
    throw 'Build or install engine/lpac.exe first. See README.md.'
}
& $python -m pip --disable-pip-version-check install 'pyinstaller==6.22.3'
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $python -m PyInstaller --noconfirm --onedir --windowed --name 'SIM Deck' `
    --distpath $DistDirectory --additional-hooks-dir hooks `
    --icon 'icons\manager.ico' --add-data 'icons:icons' --add-data 'windows_cellular.ps1:.' `
    --add-data 'search_modem.ps1:.' --add-binary 'engine\lpac.exe:engine' sim_deck.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$bundle = Join-Path (Resolve-Path -LiteralPath $DistDirectory).Path 'SIM Deck'
$licenses = Join-Path $bundle 'licenses'
New-Item -ItemType Directory -Path $licenses -Force | Out-Null
Copy-Item -LiteralPath 'LICENSE','README.md' -Destination $bundle
Get-ChildItem -File -LiteralPath 'engine' -Filter 'LICENSE*' | Copy-Item -Destination $licenses
@'
from importlib import metadata
from pathlib import Path
import shutil
import sys

target = Path(sys.argv[1])
for name in ('numpy', 'opencv-python-headless', 'pillow', 'pyserial', 'zxing-cpp', 'pyinstaller', 'pyinstaller-hooks-contrib'):
    dist = metadata.distribution(name)
    for entry in dist.files or ():
        path = dist.locate_file(entry)
        if path.is_file() and any(word in entry.name.lower() for word in ('license', 'notice', 'copying')):
            folder = target / name
            folder.mkdir(exist_ok=True)
            relative = '__'.join(entry.parts[-3:])
            shutil.copyfile(path, folder / relative)
python_license = Path(sys.base_prefix) / 'LICENSE.txt'
if python_license.is_file():
    shutil.copyfile(python_license, target / 'Python-LICENSE.txt')
'@ | & $python - $licenses
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
