@echo off
setlocal EnableExtensions

set "ROOT_DIR=%~dp0.."
for %%A in ("%ROOT_DIR%") do set "ROOT_DIR=%%~fA"
set "CSC=C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
set "ICON=%ROOT_DIR%\app\config\jarvis.ico"

if not exist "%CSC%" (
    echo [ERROR] .NET C# compiler not found at "%CSC%"
    exit /b 1
)

echo Building Slighty native Windows .exe wrappers...
"%CSC%" /nologo /optimize+ /target:winexe /win32icon:"%ICON%" /out:"%ROOT_DIR%\SLIGHTY_Setup.exe" "%ROOT_DIR%\launcher\SlightySetup.cs"
if errorlevel 1 exit /b 1

"%CSC%" /nologo /optimize+ /target:winexe /win32icon:"%ICON%" /out:"%ROOT_DIR%\app\Slighty.exe" "%ROOT_DIR%\launcher\SlightyLauncher.cs"
if errorlevel 1 exit /b 1

echo Built:
echo   - "%ROOT_DIR%\SLIGHTY_Setup.exe"
echo   - "%ROOT_DIR%\app\Slighty.exe"
exit /b 0
