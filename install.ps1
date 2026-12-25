# Installs MeetMerge for the current Windows user. No administrator rights are needed.
#   irm https://github.com/nisar87/MeetMerge/releases/latest/download/install.ps1 | iex
# Everything goes into %LOCALAPPDATA%\Programs\MeetMerge. Your meetings are kept in another folder.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # Windows PowerShell downloads very slowly with the progress bar
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $uvUrl = 'https://github.com/astral-sh/uv/releases/download/0.13.13/uv-x86_64-pc-windows-msvc.zip'
    $uvSha = 'b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a'
    $api = if ($env:MEETMERGE_UPDATE_API) { $env:MEETMERGE_UPDATE_API } else { 'https://api.github.com/repos/nisar87/MeetMerge/releases/latest' }
    $root = if ($env:MEETMERGE_INSTALL_DIR) { $env:MEETMERGE_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\MeetMerge' }

    function Get-Checked($Url, $File, $Sha) {
        Invoke-WebRequest $Url -OutFile $File -UseBasicParsing
        if ((Get-FileHash $File -Algorithm SHA256).Hash -ne $Sha) { throw "The download $(Split-Path $File -Leaf) is damaged. Please try again." }
    }

    if (-not [Environment]::Is64BitOperatingSystem) { throw 'MeetMerge needs 64-bit Windows 10 or 11.' }
    Write-Host 'Installing MeetMerge. This takes a few minutes and about 2 GB of disk space.'
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ('meetmerge-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory $tmp | Out-Null
    $oldPath = $env:PYTHONPATH
    try {
        New-Item -ItemType Directory -Force $root | Out-Null
        if (-not (Test-Path "$root\uv.exe")) {
            Get-Checked $uvUrl "$tmp\uv.zip" $uvSha
            Expand-Archive "$tmp\uv.zip" "$tmp\uv"
            Copy-Item (Get-ChildItem "$tmp\uv" -Recurse -Filter uv.exe | Select-Object -First 1).FullName "$root\uv.exe"
        }
        $release = Invoke-RestMethod $api -Headers @{ 'User-Agent' = 'MeetMerge' }
        $wheel = $release.assets | Where-Object { $_.name -like 'meetmerge-*-py3-none-any.whl' } | Select-Object -First 1
        if (-not $wheel -or "$($wheel.digest)" -notmatch '^sha256:[0-9a-f]{64}$') { throw 'The newest release is not complete. Please try again later.' }
        Get-Checked $wheel.browser_download_url "$tmp\$($wheel.name)" $wheel.digest.Substring(7)

        # From here the app's own updater does the work, so installing and updating are the same code.
        $env:UV_PYTHON_INSTALL_DIR = "$root\python"
        $env:UV_CACHE_DIR = "$root\cache"
        $env:PYTHONPATH = "$tmp\$($wheel.name)"
        & "$root\uv.exe" run --no-config --no-project --python 3.12 --python-preference only-managed python -m meetmerge.updates install --root $root
        if ($LASTEXITCODE -ne 0) { throw 'MeetMerge was not installed.' }
    } finally {
        $env:PYTHONPATH = $oldPath
        Remove-Item Env:UV_PYTHON_INSTALL_DIR, Env:UV_CACHE_DIR -ErrorAction SilentlyContinue
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }

    $exe = "$root\current\Scripts\meetmerge-gui.exe"
    if (-not $env:MEETMERGE_INSTALL_DIR) {
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Programs')) 'MeetMerge.lnk'))
        $link.TargetPath = $exe
        $link.WorkingDirectory = $root
        $link.IconLocation = "$root\current\Lib\site-packages\meetmerge\ui\assets\meetmerge.ico"
        $link.Description = 'Record, transcribe and summarise meetings'
        $link.Save()
        Write-Host 'Done. Open MeetMerge from the Start menu.'
        Start-Process $exe
    } else { Write-Host "Done: $exe" }
}
