@echo off
cd /d "%~dp0"
python -c "import pynput, customtkinter" 2>nul || pip install -r requirements.txt
start "" pythonw macro.py
