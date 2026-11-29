@echo off
setlocal
set "DIR=%~dp0"
set "HLMOD_DIR=%DIR%hlmod"

if not exist "%HLMOD_DIR%\Lib" goto missing_python
set "PYTHONHOME=%HLMOD_DIR%"
set "PYTHONPATH=%HLMOD_DIR%"
"%HLMOD_DIR%\hl.exe" %*
exit /b %ERRORLEVEL%

:missing_python
echo Error: Directory "%HLMOD_DIR%\Lib" does not exist.
exit /b 1
