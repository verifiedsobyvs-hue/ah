@echo off
setlocal
cd /d "%~dp0"
title Alpha Harness

where uv >nul 2>nul
if errorlevel 1 (
  echo Installing uv, the tool that fetches Python 3.14 and the app's packages. One time only...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
  set "PATH=%USERPROFILE%\.local\bin;%PATH%"
  where uv >nul 2>nul
  if errorlevel 1 (
    echo Could not install uv. Install it from https://docs.astral.sh/uv/ then run this file again.
    pause & exit /b 1
  )
)

if not exist "backend\src\alpha_harness\web\index.html" (
  where pnpm >nul 2>nul
  if errorlevel 1 (
    echo The built screen is missing and pnpm is not installed. Install Node.js and pnpm, or ask for the prebuilt zip.
    pause & exit /b 1
  )
  echo Building the screens. One time only...
  pushd frontend
  call pnpm install && call pnpm exec vite build
  popd
)

echo Starting Alpha Harness. It opens in your browser at http://127.0.0.1:8000
echo Keep this window open while you work. Close it to stop the app.
cd backend
uv run alpha-harness
if errorlevel 1 pause
