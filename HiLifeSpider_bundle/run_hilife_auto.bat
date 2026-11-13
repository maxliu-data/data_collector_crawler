@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ASCII-only Windows scheduler launcher for HiLifeSpider.
set "WORKDIR=%~dp0"
set "PYTHON=D:\miniconda3\envs\py314\python.exe"
set "CDP=http://127.0.0.1:9222"
set "PROFILE=D:\chrome-hilife-profile"
set "LANDING=https://www.hilife.com.tw/page/product/58"
set "OUTPUT=%WORKDIR%output\hilife_new_products.json"
set "RAWDIR=%WORKDIR%raw_hilife"
set "LOGDIR=%WORKDIR%logs"
set "LOGFILE=%LOGDIR%\hilife_spider.log"

set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"

if not exist "%PYTHON%" (
  echo ERROR: Python not found: "%PYTHON%"
  exit /b 11
)
if not exist "%WORKDIR%HiLifeSpider.py" (
  echo ERROR: HiLifeSpider.py not found in "%WORKDIR%"
  exit /b 12
)
if not exist "%CHROME%" (
  echo ERROR: Google Chrome not found.
  exit /b 31
)

if not exist "%LOGDIR%" mkdir "%LOGDIR%"
if not exist "%RAWDIR%" mkdir "%RAWDIR%"
if not exist "%WORKDIR%output" mkdir "%WORKDIR%output"
cd /d "%WORKDIR%" || exit /b 16

>>"%LOGFILE%" echo.
>>"%LOGFILE%" echo ==================================================
>>"%LOGFILE%" echo START %date% %time%

call :check_cdp
if errorlevel 1 (
  echo INFO: Chrome CDP is not running. Starting dedicated Chrome...
  >>"%LOGFILE%" echo INFO: Starting Chrome CDP.
  start "HiLife Chrome CDP" "%CHROME%" --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="%PROFILE%" --no-first-run --no-default-browser-check "%LANDING%"

  set "READY=0"
  for /L %%I in (1,1,20) do (
    if "!READY!"=="0" (
      timeout /t 1 /nobreak >nul
      call :check_cdp
      if not errorlevel 1 set "READY=1"
    )
  )
  if "!READY!"=="0" (
    echo ERROR: Chrome started but CDP was not available after 20 seconds.
    echo Check Chrome profile lock and port 9222.
    >>"%LOGFILE%" echo ERROR: CDP startup timeout.
    exit /b 10
  )
)

echo INFO: Chrome CDP is available.
"%PYTHON%" "%WORKDIR%HiLifeSpider.py" --cdp-url "%CDP%" --raw-dir "%RAWDIR%" --output "%OUTPUT%" --no-fallback --verbose >>"%LOGFILE%" 2>&1
set "EXITCODE=%ERRORLEVEL%"

if not "%EXITCODE%"=="0" (
  echo ERROR: HiLifeSpider failed. ExitCode=%EXITCODE%
  echo Check log: "%LOGFILE%"
  >>"%LOGFILE%" echo END %date% %time% EXITCODE=%EXITCODE%
  exit /b %EXITCODE%
)
if not exist "%OUTPUT%" (
  echo ERROR: JSON output was not created.
  exit /b 20
)
for %%F in ("%OUTPUT%") do set "OUTPUTSIZE=%%~zF"
if !OUTPUTSIZE! LSS 100 (
  echo ERROR: JSON output is too small: !OUTPUTSIZE! bytes
  exit /b 21
)

echo SUCCESS: "%OUTPUT%"
echo Log: "%LOGFILE%"
>>"%LOGFILE%" echo END %date% %time% EXITCODE=0
exit /b 0

:check_cdp
powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "try { Invoke-RestMethod -Uri 'http://127.0.0.1:9222/json/version' -TimeoutSec 3 | Out-Null; exit 0 } catch { exit 1 }"
exit /b %ERRORLEVEL%
