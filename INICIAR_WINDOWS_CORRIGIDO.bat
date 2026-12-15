@echo off
setlocal
cd /d "%~dp0"
if not exist "run_phase2.py" goto pasta
set "PYEXE=%LOCALAPPDATA%\Python\pythoncore-3.12-64\python.exe"
if not exist "%PYEXE%" goto erro_python
"%PYEXE%" -c "import sys; assert sys.version_info[:2] == (3,12)" || goto erro_python
if not exist ".venv312\Scripts\python.exe" (
  "%PYEXE%" -m venv .venv312 || goto erro
)
".venv312\Scripts\python.exe" -m pip install -r requirements.txt || goto erro
".venv312\Scripts\python.exe" run_phase2.py || goto erro
exit /b 0
:pasta
echo Coloque este arquivo na pasta principal, ao lado de run_phase2.py.
pause
exit /b 1
:erro_python
echo Python 3.12 nao encontrado no caminho informado: %PYEXE%
pause
exit /b 1
:erro
echo Falha ao preparar ou iniciar o sistema. Confira a mensagem acima.
pause
exit /b 1
