@echo off
setlocal
cd /d "%~dp0"
python seat_panel.py
if errorlevel 1 pause
