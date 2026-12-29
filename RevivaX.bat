@echo off
setlocal DisableDelayedExpansion
set "REVIVAX_LAUNCHER=%~f0"

powershell.exe -NoProfile -NonInteractive -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 0 }; exit 1"
if not errorlevel 1 goto :LAUNCH
if /I "%~1"=="--elevated" exit /b 1

echo  [RevivaX] Solicitando privilegios de Administrador...
powershell.exe -NoProfile -NonInteractive -Command "try { Start-Process -FilePath $env:ComSpec -ArgumentList ('/d /c ' + [char]34 + [char]34 + $env:REVIVAX_LAUNCHER + [char]34 + ' --elevated' + [char]34) -Verb RunAs -ErrorAction Stop } catch { exit 1 }"
exit /b %errorlevel%

:LAUNCH
cls
echo.
echo  ╔══════════════════════════════════════════════════════╗
echo  ║         RevivaX — Data Recovery System              ║
echo  ║        Sistema de Recuperacao de Arquivos            ║
echo  ╚══════════════════════════════════════════════════════╝
echo.

pushd "%~dp0" || exit /b 1

python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if %errorlevel% neq 0 (
    echo  [ERRO] Python 3.10 ou superior nao encontrado no PATH.
    echo.
    echo  Instale o Python 3.10 ou superior em:
    echo    https://www.python.org/downloads/
    echo.
    echo  Certifique-se de marcar "Add Python to PATH" durante a instalacao.
    echo.
    pause
    exit /b 1
)

echo  Verificando dependencias...
python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo  [ERRO] Falha ao preparar as dependencias.
    pause
    exit /b 1
)

echo  Iniciando RevivaX...
echo  A janela do RevivaX sera aberta automaticamente.
echo.
echo  Para encerrar, feche o RevivaX.
echo.

python main.py
set "REVIVAX_EXIT_CODE=%errorlevel%"

echo.
echo  RevivaX encerrado.
pause
exit /b %REVIVAX_EXIT_CODE%
