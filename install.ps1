# One-click installer for AGY Screen Share plugin on Windows
$ErrorActionPreference = 'Stop'

Write-Host "=== AGY Screen Share 外掛安裝程式 ===" -ForegroundColor Cyan

# 1. Detect Python 3.10+
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    $pythonCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $pythonCmd) {
    throw "找不到 Python！請先安裝 Python 3.10 以上版本並勾選 Add to PATH。"
}

$pythonExe = (& $pythonCmd.Source -c "import sys; print(sys.executable)").Trim()
$pythonVer = (& $pythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
Write-Host "偵測到 Python $pythonVer : $pythonExe" -ForegroundColor Green
if ([version]$pythonVer -lt [version]'3.10') {
    throw "請先升級至 Python 3.10 或更新版本。"
}

# 2. Verify Pillow (install if missing)
$hasPillow = $true
try {
    & $pythonExe -c "import PIL" 2>$null
    if ($LASTEXITCODE -ne 0) { $hasPillow = $false }
} catch {
    $hasPillow = $false
}
if (-not $hasPillow) {
    Write-Host "正在安裝必要套件 Pillow..." -ForegroundColor Yellow
    & $pythonExe -m pip install --user pillow
    if ($LASTEXITCODE -ne 0) {
        throw "Pillow 安裝失敗，請手動執行：pip install pillow"
    }
}

# 3. Verify Tkinter
& $pythonExe -c "import tkinter" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "目前 Python 缺少 tkinter。請安裝含 Tcl/Tk 的 Python，控制列啟動後才能分享。"
}

# 4. Copy plugin files to %USERPROFILE%\.gemini\config\plugins\screen-share
$repoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$targetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\screen-share"
New-Item -ItemType Directory -Path "$targetDir\server", "$targetDir\rules", "$targetDir\skills\screen-share" -Force | Out-Null

Copy-Item "$repoDir\plugin.json" "$targetDir\plugin.json" -Force
Copy-Item "$repoDir\README.md" "$targetDir\README.md" -Force
Copy-Item "$repoDir\rules\AGENTS.md" "$targetDir\rules\AGENTS.md" -Force
Copy-Item "$repoDir\skills\screen-share\SKILL.md" "$targetDir\skills\screen-share\SKILL.md" -Force
Copy-Item "$repoDir\server\*.py" "$targetDir\server\" -Force
Copy-Item "$repoDir\server\*.ps1" "$targetDir\server\" -Force

# 5. Generate machine-specific mcp_config.json
$mcpServerPy = Join-Path $targetDir "server\mcp_server.py"
$mcpConfig = [ordered]@{
    mcpServers = [ordered]@{
        "screen-share-mcp" = [ordered]@{
            command = $pythonExe
            args    = @($mcpServerPy)
        }
    }
}
$mcpJson = $mcpConfig | ConvertTo-Json -Depth 5
[System.IO.File]::WriteAllText((Join-Path $targetDir "mcp_config.json"), $mcpJson, [System.Text.UTF8Encoding]::new($false))

# 6. Generate launcher .cmd using detected pythonw.exe (fallback to python.exe)
$pythonwExe = Join-Path (Split-Path -Parent $pythonExe) "pythonw.exe"
if (-not (Test-Path $pythonwExe)) { $pythonwExe = $pythonExe }
$launcher = "@echo off`r`nstart `"`" `"$pythonwExe`" `"%~dp0server\share_ui.py`"`r`n"
[System.IO.File]::WriteAllText((Join-Path $targetDir "啟動螢幕分享控制列.cmd"), $launcher, [System.Text.UTF8Encoding]::new($false))

Write-Host ""
Write-Host "安裝完成！外掛位置：$targetDir" -ForegroundColor Green
Write-Host "接下來只要在 Antigravity 裡說「打開螢幕分享控制列」，或點選左側「外掛程式」確認 Screen Share 已啟用即可開始使用。" -ForegroundColor Cyan
