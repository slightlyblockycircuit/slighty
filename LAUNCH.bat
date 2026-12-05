@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "Slighty" pythonw main.py
  exit /b 0
)
where pyw >nul 2>nul
if %errorlevel%==0 (
  start "Slighty" pyw -3.11 main.py
  exit /b 0
)
start "Slighty" python main.py
