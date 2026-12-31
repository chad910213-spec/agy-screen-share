. "$PSScriptRoot\setup-common.ps1"
if ($registration) {
    Push-Location -LiteralPath $codexRoot
    try {
        & $codex mcp remove $serverName
        if ($LASTEXITCODE -ne 0) { throw '無法解除 MCP 註冊，未移除程式檔案。' }
    } finally { Pop-Location }
}

# Never delete an entire tree. Only the identified package's known files are removed.
foreach ($file in 'audio_buffer','demo_recap','event_memory','ocr_queue','review_screen','session_review','uia_reader','frame_buffer','mcp_server','redaction','sampling','share_state','share_ui','win_capture') {
    $path = Join-Path $target "server\$file.py"
    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path -Force }
}
foreach ($name in 'server\wasapi_loopback.ps1','state\settings.json','README.md','LICENSE') {
    $path = Join-Path $target $name
    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path -Force }
}
$skillFile = Join-Path $skillDir 'SKILL.md'
if (Test-Path -LiteralPath $skillFile -PathType Leaf) { Remove-Item -LiteralPath $skillFile -Force }
foreach ($dir in (Join-Path $target 'server'), (Join-Path $target 'state'), $skillDir, $target) {
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) { continue }
    if (-not (Get-ChildItem -LiteralPath $dir -Force | Where-Object { $_.Name -ne '.screen-share-owner' })) {
        $file = Join-Path $dir '.screen-share-owner'
        if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
        [IO.Directory]::Delete($dir, $false)
    }
}
Write-Host '已移除 Codex Screen Share。請重新啟動 Codex。' -ForegroundColor Green
