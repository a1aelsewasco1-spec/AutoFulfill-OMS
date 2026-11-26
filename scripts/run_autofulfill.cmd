@echo off
setlocal
set "ROOT_DIR=%~dp0.."
set "PY_EXE="

if exist "%ROOT_DIR%\.venv\Scripts\python.exe" (
    set "PY_EXE=%ROOT_DIR%\.venv\Scripts\python.exe"
)
if not defined PY_EXE (
    for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY_EXE set "PY_EXE=%%P"
)
if not defined PY_EXE (
    echo [ERROR] Python 3.10+ not found. Please install Python or create .venv first.
    exit /b 1
)

set "PYTHONIOENCODING=utf-8"
pushd "%ROOT_DIR%"
"%PY_EXE%" -m shipper.cli %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
