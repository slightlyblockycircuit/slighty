@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Slighty - setup and launch

echo.
echo  Slighty - one-click setup and launch
echo  ------------------------------------
echo.

rem --- find Python, install it if there is none ---------------------------
set "LAUNCH=py -3.11"
set "PYW=pyw -3.11"
py -3.11 --version >nul 2>nul
if errorlevel 1 goto TRY_PYTHON
goto HAVE_PY

:TRY_PYTHON
set "LAUNCH=python"
set "PYW=pythonw"
python --version >nul 2>nul
if errorlevel 1 goto INSTALL_PY
goto HAVE_PY

:INSTALL_PY
echo Python was not found. Installing Python 3.11 with winget...
where winget >nul 2>nul
if errorlevel 1 goto NO_WINGET
winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
set LAUNCH="%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
set PYW="%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if exist %LAUNCH% goto HAVE_PY
echo Python installed but the executable was not found at the expected path.
goto FAILED

:NO_WINGET
echo winget is not available. Install Python 3.11 from python.org first,
echo then double-click START.bat again.
goto FAILED

:HAVE_PY
echo Using Python: %LAUNCH%
echo.
echo Installing libraries. The first run takes a few minutes...
%LAUNCH% -m pip install --upgrade pip
%LAUNCH% setup.py
if errorlevel 1 goto FAILED

echo.
echo Installing the local hearing and voice extras...
%LAUNCH% -m pip install faster-whisper piper-tts

echo.
choice /C YN /M "Also install Ollama and the local model for offline use"
if errorlevel 2 goto OLLAMA_DONE
winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
  "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" pull qwen3:1.7b
)

:OLLAMA_DONE
echo.
echo Installing Slighty to your Windows Programs folder and creating Desktop shortcut...
%LAUNCH% -m core.install_app --install
if exist "%LOCALAPPDATA%\Programs\Slighty\main.py" (
  cd /d "%LOCALAPPDATA%\Programs\Slighty"
)

echo.
echo Starting Slighty without a console window...
start "Slighty" %PYW% main.py
echo.
echo Done. The floating Slighty core and Desktop shortcut are ready.
echo On first launch, choose Red (Gemini API), Blue (Local AI), or Black (OpenCode) — or import memory from an older version.
timeout /t 6 >nul
exit /b 0

:FAILED
echo.
echo Setup did not finish. Read the error above and run START.bat again.
pause
exit /b 1
