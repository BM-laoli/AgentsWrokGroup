@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    uv venv --python 3.11 .venv || goto failed
)
if not exist ".venv\Lib\site-packages\mcp\__init__.py" (
    uv pip install --python .venv\Scripts\python.exe -r requirements.txt || goto failed
)
if not exist "01-pi-runtime\node_modules\@earendil-works\pi-agent-core\package.json" (
    call npm.cmd --prefix 01-pi-runtime ci --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/ || goto failed
)
echo Orbit P2 - Close this window to stop the local service.
".venv\Scripts\python.exe" -B -X utf8 webapp.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo Cannot launch Orbit. Check Python 3.11, uv, Node 22.19+ and npm.
pause
exit /b 1
