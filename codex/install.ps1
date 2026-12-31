. "$PSScriptRoot\setup-common.ps1"

$pythonCmd = Get-Command python.exe,py.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $pythonCmd) { throw '請先安裝 Python 3.10 以上 64 位元版本，並包含 Tcl/Tk。' }
$env:PYTHONIOENCODING = 'utf-8'
$python = & $pythonCmd.Source -c "import sys, tkinter; assert sys.version_info >= (3,10) and sys.maxsize > 2**32; print(sys.executable)"
if ($LASTEXITCODE -ne 0 -or -not $python) { throw '需要 64 位元 Python 3.10 以上與 tkinter。' }
& $python -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('PIL') else 1)"
if ($LASTEXITCODE -ne 0) {
    & $python -m pip install --user "Pillow>=9.1"
    if ($LASTEXITCODE -ne 0) { throw '安裝 Pillow 失敗。' }
}
& $python -c "from PIL import Image,ImageTk; assert hasattr(Image, 'Resampling')"
if ($LASTEXITCODE -ne 0) { throw '請先將 Pillow 升級至 9.1 以上。' }

foreach ($dir in $target, $skillDir) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Set-Content -LiteralPath (Join-Path $dir '.screen-share-owner') -Value $marker -Encoding ASCII
    }
}
$serverDir = Join-Path $target 'server'
New-Item -ItemType Directory -Path $serverDir -Force | Out-Null
foreach ($source in Get-ChildItem -LiteralPath "$PSScriptRoot\server" -Filter '*.py' -File) {
    Copy-Item -LiteralPath $source.FullName -Destination $serverDir -Force
}
Copy-Item -LiteralPath "$PSScriptRoot\server\wasapi_loopback.ps1" -Destination $serverDir -Force
Copy-Item -LiteralPath "$PSScriptRoot\skills\codex-screen-share\SKILL.md" -Destination $skillDir -Force
Copy-Item -LiteralPath "$PSScriptRoot\README.md","$PSScriptRoot\LICENSE" -Destination $target -Force
Push-Location -LiteralPath $codexRoot
try {
    if (-not $registration -or $registration.transport.command -ne $python) {
        & $codex mcp add $serverName -- $python -B $serverScript
        if ($LASTEXITCODE -ne 0) { throw '註冊失敗，請使用移除程式清除本次複製的檔案。' }
    }
    $entry = Get-ScreenShareRegistration
    if (-not $entry) { throw '未找到已註冊的 screen_share。' }
    Assert-ScreenShareRegistration $entry
    if (-not $entry.enabled) { Write-Warning '此服務目前已停用，請在 Codex 設定中啟用 screen_share。' }
} finally { Pop-Location }
Write-Host "Codex Screen Share 已安裝在 $target" -ForegroundColor Green
Write-Host '請重新啟動 Codex，在新對話輸入「打開 Codex 螢幕分享控制列」。'
