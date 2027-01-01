@echo off
cd /d "%~dp0"
python -c "from PyQt5.QtWidgets import QApplication" 2>nul
if errorlevel 1 (
  echo Please install PyQt5 with: python -m pip install -r requirements.txt
  pause
  exit /b 1
)
start "" pythonw.exe "%~dp0tomato_potato.py"
