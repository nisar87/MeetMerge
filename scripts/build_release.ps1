# Builds the files of one release into dist\release. Used by .github\workflows\release.yml; works on a PC too.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Split-Path $PSScriptRoot)
$out = 'dist\release'
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory $out | Out-Null
uv build --wheel --out-dir $out
Remove-Item "$out\.gitignore" -ErrorAction SilentlyContinue
$list = uv export --frozen --no-dev --no-emit-project --no-header --format requirements-txt
# The updater reads the Python version from the first line (meetmerge\updates\install.py, python_version).
[IO.File]::WriteAllText("$PWD\$out\requirements.txt", "# python: 3.12`n" + ($list -join "`n") + "`n")
Copy-Item install.ps1 $out
Get-ChildItem $out | Select-Object Name, Length
