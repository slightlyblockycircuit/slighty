@echo off
setlocal EnableExtensions EnableDelayedExpansion

set "APP_DIR=%~1"
if "%APP_DIR%"=="" set "APP_DIR=%~dp0..\app"
for %%A in ("%APP_DIR%") do set "APP_DIR=%%~fA"

set "IS_ELEVATED=0"
set "NO_LAUNCH=0"
set "OWNER_USER=%USERNAME%"
if /I "%~2"=="--elevated" (
    set "IS_ELEVATED=1"
    if not "%~3"=="" set "OWNER_USER=%~3"
)
if /I "%~4"=="--no-launch" set "NO_LAUNCH=1"

echo.
echo ======================================================
echo   Slighty V0.2.1 - Setup, Program Files Install ^& Launch
echo ======================================================
echo.

call :resolve_python
if not defined PY_EXE (
    echo [1/4] Python 3.11+ not found. Attempting automatic install via winget...
    winget install --id Python.Python.3.11 -e --source winget --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo.
        echo [ERROR] Automatic Python install failed.
        echo Please install Python 3.11 ^(64-bit^) from https://www.python.org/downloads/
        echo Make sure "Add Python to PATH" is checked, then run SLIGHTY_launch.bat again.
        pause
        exit /b 1
    )
    call :resolve_python
)

if not defined PY_EXE (
    echo [ERROR] Could not locate Python 3.11+ executable after installation.
    echo Close and re-run SLIGHTY_launch.bat once your terminal refreshes PATH.
    pause
    exit /b 1
)

for %%I in ("%PY_EXE%") do set "PY_DIR=%%~dpI"
set "PYW_EXE=%PY_DIR%pythonw.exe"
if not exist "%PYW_EXE%" set "PYW_EXE=%PY_EXE%"

set "PYTHONPATH=%APP_DIR%"

for /f "delims=" %%D in ('"%PY_EXE%" -m core.install_app --print-dir') do set "INSTALL_DIR=%%D"
if "%INSTALL_DIR%"=="" set "INSTALL_DIR=%ProgramFiles%\Slighty"

echo [1/4] Python       : %PY_EXE%
echo [2/4] Install path : %INSTALL_DIR%

rem Check if install target already grants write permissions or if we need UAC elevation
set "CAN_WRITE=0"
if exist "%INSTALL_DIR%" (
    (type nul > "%INSTALL_DIR%\.slighty_acl_probe") 2>nul
    if not errorlevel 1 (
        del /f /q "%INSTALL_DIR%\.slighty_acl_probe" >nul 2>&1
        set "CAN_WRITE=1"
    )
)

net session >nul 2>&1
if not errorlevel 1 set "CAN_WRITE=1"

if "%CAN_WRITE%"=="0" (
    if "%IS_ELEVATED%"=="0" (
        echo.
        echo Requesting Administrator permission ^(UAC^) to install Slighty into:
        echo   "%INSTALL_DIR%"
        set "ELEV_WRAP=%TEMP%\slighty_uac_install.cmd"
        (
            echo @echo off
            echo call "%~f0" "%APP_DIR%" --elevated "%USERNAME%"
            echo exit /b %%ERRORLEVEL%%
        ) > "!ELEV_WRAP!"
        powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Start-Process -FilePath $env:ELEV_WRAP -Verb RunAs -Wait -PassThru; exit $p.ExitCode"
        set "ELEV_RC=!ERRORLEVEL!"
        if exist "!ELEV_WRAP!" del /f /q "!ELEV_WRAP!" >nul 2>&1
        if not "!ELEV_RC!"=="0" (
            echo [WARN] Administrator elevation was cancelled or failed ^(code !ELEV_RC!^).
            if not exist "%INSTALL_DIR%\main.py" (
                pause
                exit /b 1
            )
        )
        goto :launch_app
    )
)

"%PY_EXE%" -m core.install_app --check-deps --source "%APP_DIR%" --target "%INSTALL_DIR%" >nul 2>&1
if errorlevel 1 (
    echo [3/4] Installing required dependencies ^(first run or updated requirements^)...
    "%PY_EXE%" -m pip install --upgrade pip --quiet
    "%PY_EXE%" "%APP_DIR%\setup.py"
    if errorlevel 1 (
        echo [WARN] setup.py reported an issue; installing core requirements directly...
        "%PY_EXE%" -m pip install -r "%APP_DIR%\requirements.txt"
    )
    echo       Installing local voice engine ^(faster-whisper + piper-tts^)...
    "%PY_EXE%" -m pip install faster-whisper piper-tts
    "%PY_EXE%" -m core.install_app --install --source "%APP_DIR%" --target "%INSTALL_DIR%" --owner "%OWNER_USER%"
    "%PY_EXE%" -m core.install_app --mark-deps --source "%APP_DIR%" --target "%INSTALL_DIR%"
) else (
    echo [3/4] Dependencies already up to date.
    echo [4/4] Refreshing Slighty in Program Files ^& shortcuts...
    "%PY_EXE%" -m core.install_app --install --source "%APP_DIR%" --target "%INSTALL_DIR%" --owner "%OWNER_USER%"
)

if "%IS_ELEVATED%"=="1" (
    echo Installation into "%INSTALL_DIR%" finished.
    exit /b 0
)
if "%NO_LAUNCH%"=="1" exit /b 0

:launch_app
set "LAUNCH_DIR=%INSTALL_DIR%"
if not exist "%LAUNCH_DIR%\main.py" set "LAUNCH_DIR=%APP_DIR%"

echo.
echo Starting Slighty from "%LAUNCH_DIR%"...
if exist "%LAUNCH_DIR%\Slighty.exe" (
    start "Slighty" /D "%LAUNCH_DIR%" "%LAUNCH_DIR%\Slighty.exe"
) else (
    start "Slighty" /D "%LAUNCH_DIR%" "%PYW_EXE%" "%LAUNCH_DIR%\main.py"
)
if errorlevel 1 (
    echo [ERROR] Failed to start Slighty. Launching with console output for diagnostics...
    "%PY_EXE%" "%LAUNCH_DIR%\main.py"
    pause
    exit /b 1
)

exit /b 0

:resolve_python
set "PY_EXE="
py -3.11 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    for /f "delims=" %%I in ('py -3.11 -c "import sys; print(sys.executable)"') do set "PY_EXE=%%I"
    exit /b 0
)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if not errorlevel 1 (
    for /f "delims=" %%I in ('py -3 -c "import sys; print(sys.executable)"') do set "PY_EXE=%%I"
    exit /b 0
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if not errorlevel 1 (
    for /f "delims=" %%I in ('python -c "import sys; print(sys.executable)"') do set "PY_EXE=%%I"
    exit /b 0
)
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%ProgramFiles%\Python311\python.exe"
    "%ProgramFiles%\Python312\python.exe"
) do (
    if exist %%~P (
        set "PY_EXE=%%~P"
        exit /b 0
    )
)
exit /b 1
