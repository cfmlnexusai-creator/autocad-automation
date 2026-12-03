@echo off
REM AI AutoCAD Assistant.
REM
REM   start.bat                 interactive: asks for an input file and a description
REM   start.bat doctor          environment check
REM   start.bat demo            POC 1 as a dry run (no AutoCAD needed; uses the AI)
REM   start.bat <anything...>   passed straight through to main.py
REM
REM Structured with GOTO labels rather than parenthesised IF blocks: caret line
REM continuation inside parentheses is a long-standing cmd.exe parsing trap.

setlocal
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

if "%~1"=="" goto interactive
if /i "%~1"=="demo" goto demo
goto passthrough

:interactive
%PY% main.py interactive
goto done

:demo
%PY% main.py run --input "inputs\poc1_column_schedule.xlsx" --prompt "Draw the ground floor column layout with grid lines, column tags and overall dimensions" --dry-run --yes
goto done

:passthrough
%PY% main.py %*
goto done

:done
set "RUN_STATUS=%ERRORLEVEL%"
echo.
pause
endlocal & exit /b %RUN_STATUS%
