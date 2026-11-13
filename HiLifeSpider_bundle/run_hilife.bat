@echo off
setlocal EnableExtensions

rem Keep this BAT file ASCII-only so it works in paths containing Chinese characters.
rem WORKDIR is the folder that contains this BAT file.
set "WORKDIR=%~dp0"
set "PYTHON=D:\miniconda3\envs\py314\python.exe"
set "CDP=http://127.0.0.1:9222"
set "OUTPUT=%WORKDIR%output\hilife_new_products.json"
set "RAWDIR=%WORKDIR%raw_hilife"
set "LOGDIR=%WORKDIR%logs"
set "LOGFILE=%LOGDIR%\hilife_spider.log"

if not exist "%PYTHON%" (
  echo ERROR: Python not found: "%PYTHON%"
  exit /b 11
)

if not exist "%WORKDIR%HiLifeSpider.py" (
  echo ERROR: HiLifeSpider.py not found in "%WORKDIR%"
  exit /b 12
)

if not exist "%LOGDIR%" mkdir "%LOGDIR%"
if errorlevel 1 (
  echo ERROR: Cannot create log directory: "%LOGDIR%"
  exit /b 13
)

if not exist "%RAWDIR%" mkdir "%RAWDIR%"
if errorlevel 1 (
  echo ERROR: Cannot create raw directory: "%RAWDIR%"
  exit /b 14
)

if not exist "%WORKDIR%output" mkdir "%WORKDIR%output"
if errorlevel 1 (
  echo ERROR: Cannot create output directory: "%WORKDIR%output"
  exit /b 15
)

cd /d "%WORKDIR%"
if errorlevel 1 (
  echo ERROR: Cannot enter working directory: "%WORKDIR%"
  exit /b 16
)

>>"%LOGFILE%" echo.
>>"%LOGFILE%" echo ==================================================
>>"%LOGFILE%" echo START %date% %time%
>>"%LOGFILE%" echo WORKDIR=%WORKDIR%

rem Verify that Chrome remote debugging is available.
powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command ^
  "try { Invoke-RestMethod -Uri '%CDP%/json/version' -TimeoutSec 5 ^| Out-Null; exit 0 } catch { exit 1 }"

if errorlevel 1 (
  echo ERROR: Chrome CDP is not available at %CDP%
  >>"%LOGFILE%" echo ERROR: Chrome CDP is not available at %CDP%
  >>"%LOGFILE%" echo END %date% %time% EXITCODE=10
  exit /b 10
)

"%PYTHON%" "%WORKDIR%HiLifeSpider.py" ^
  --cdp-url "%CDP%" ^
  --raw-dir "%RAWDIR%" ^
  --output "%OUTPUT%" ^
  --no-fallback ^
  --verbose >>"%LOGFILE%" 2>&1

set "EXITCODE=%ERRORLEVEL%"

if not "%EXITCODE%"=="0" (
  echo ERROR: HiLifeSpider failed. ExitCode=%EXITCODE%
  echo Check log: "%LOGFILE%"
  >>"%LOGFILE%" echo END %date% %time% EXITCODE=%EXITCODE%
  exit /b %EXITCODE%
)

if not exist "%OUTPUT%" (
  echo ERROR: JSON output was not created: "%OUTPUT%"
  >>"%LOGFILE%" echo ERROR: JSON output was not created.
  >>"%LOGFILE%" echo END %date% %time% EXITCODE=20
  exit /b 20
)

for %%F in ("%OUTPUT%") do set "OUTPUTSIZE=%%~zF"
if %OUTPUTSIZE% LSS 100 (
  echo ERROR: JSON output is too small: %OUTPUTSIZE% bytes
  >>"%LOGFILE%" echo ERROR: JSON output is too small: %OUTPUTSIZE% bytes
  >>"%LOGFILE%" echo END %date% %time% EXITCODE=21
  exit /b 21
)

echo SUCCESS: "%OUTPUT%"
echo Log: "%LOGFILE%"
>>"%LOGFILE%" echo SUCCESS: %OUTPUT%
>>"%LOGFILE%" echo END %date% %time% EXITCODE=0
exit /b 0
