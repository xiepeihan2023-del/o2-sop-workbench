@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0o2_agent\run.ps1" workbench --state "o2_agent/workbench-state" --config "o2_agent/runs/release/config/config.json" --port 0 --open-browser
if errorlevel 1 pause
