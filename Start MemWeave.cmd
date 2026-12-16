@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\setup_windows.ps1" %*
set "MEMWEAVE_SETUP_EXIT=%ERRORLEVEL%"
if not "%MEMWEAVE_SETUP_EXIT%"=="0" if "%~1"=="" pause
exit /b %MEMWEAVE_SETUP_EXIT%
