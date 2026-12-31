@echo off
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0server\share_ui.py"
    exit /b 0
)
where pyw >nul 2>nul
if %errorlevel%==0 (
    start "" pyw "%~dp0server\share_ui.py"
    exit /b 0
)
start "" python "%~dp0server\share_ui.py"
