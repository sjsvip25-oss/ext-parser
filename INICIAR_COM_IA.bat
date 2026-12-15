@echo off
setlocal
cd /d "%~dp0"
if not exist "run_phase2.py" goto erro
if exist ".venv312\Scripts\python.exe" (
  ".venv312\Scripts\python.exe" iniciar_com_ia.py
  goto fim
)
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" iniciar_com_ia.py
  goto fim
)
:erro
echo Execute primeiro o inicializador normal para criar o ambiente Python.
pause
exit /b 1
:fim
if errorlevel 1 pause
