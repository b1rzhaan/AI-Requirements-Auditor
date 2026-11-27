@echo off
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 goto error
)
set "PYTHON=.venv\Scripts\python.exe"
"%PYTHON%" -c "import auditor, fastapi, sqlalchemy, uvicorn" > nul 2>&1
if errorlevel 1 (
  "%PYTHON%" -m pip install -e .
  if errorlevel 1 goto error
)
if not exist ".env" copy /y ".env.example" ".env" > nul
if not exist "web\node_modules\next\dist\bin\next" (
  pushd web
  call npm.cmd ci
  if errorlevel 1 (
    popd
    goto error
  )
  popd
)
"%PYTHON%" scripts\serve.py
if errorlevel 1 goto error
exit /b 0
:error
echo Auditor failed to start. See the message above.
exit /b 1
