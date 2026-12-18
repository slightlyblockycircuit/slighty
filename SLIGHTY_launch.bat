@echo off
setlocal EnableExtensions
title Slighty Launcher

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"

set "LAUNCHER_SCRIPT=%ROOT_DIR%\launcher\slighty_bootstrap.cmd"
set "APP_DIR=%ROOT_DIR%\app"

if not exist "%LAUNCHER_SCRIPT%" (
    echo [ERROR] Missing "%LAUNCHER_SCRIPT%". Please extract the full Slighty folder.
    pause
    exit /b 1
)

if not exist "%APP_DIR%\main.py" (
    echo [ERROR] Missing "%APP_DIR%\main.py". Please extract the full Slighty folder.
    pause
    exit /b 1
)

call "%LAUNCHER_SCRIPT%" "%APP_DIR%"
exit /b %ERRORLEVEL%
