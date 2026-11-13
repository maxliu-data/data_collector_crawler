@echo off
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
set "PROFILE=D:\chrome-hilife-profile"

if not exist "%CHROME%" (
    set "CHROME=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
)

start "" "%CHROME%" ^
  --remote-debugging-port=9222 ^
  --remote-debugging-address=127.0.0.1 ^
  --user-data-dir="%PROFILE%" ^
  --no-first-run ^
  --no-default-browser-check ^
  "https://www.hilife.com.tw/page/detail-product/58/c000162"

exit /b 0