@echo off
title Gleaner
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
    python -m gleaner %*
) else (
    py -m gleaner %*
)
if errorlevel 1 pause
