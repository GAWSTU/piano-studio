@echo off
cd /d "%~dp0"
python piano_studio.py
if errorlevel 1 pause
