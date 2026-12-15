@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv
  if errorlevel 1 goto erro
)
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto erro
echo Abra http://escritura.local:8765 no navegador.
.venv\Scripts\python.exe run.py
if errorlevel 1 goto erro
exit /b 0
:erro
echo Falha ao iniciar. Confira a instalacao do Python e a conexao de internet.
pause
exit /b 1
