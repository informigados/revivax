@echo off
:: ============================================================
::  RevivaX — Launcher com Elevação Automática de Privilégios
::  Solicita privilégios de Administrador via UAC se necessário
:: ============================================================
setlocal DisableDelayedExpansion
set "REVIVAX_LAUNCHER=%~f0"

powershell.exe -NoProfile -NonInteractive -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 0 }; exit 1"
if not errorlevel 1 goto :LAUNCH
if /I "%~1"=="--elevated" exit /b 1

echo  [RevivaX] Solicitando privilegios de Administrador...
powershell.exe -NoProfile -NonInteractive -Command "try { Start-Process -FilePath $env:ComSpec -ArgumentList ('/d /c ' + [char]34 + [char]34 + $env:REVIVAX_LAUNCHER + [char]34 + ' --elevated' + [char]34) -Verb RunAs -ErrorAction Stop } catch { exit 1 }"
exit /b %errorlevel%

:LAUNCH
:: ── Rodando como Administrador ─────────────────────────────────────────────
cls
echo.
echo  ╔══════════════════════════════════════════════════════╗
echo  ║         RevivaX — Data Recovery System              ║
echo  ║        Sistema de Recuperacao de Arquivos            ║
echo  ╚══════════════════════════════════════════════════════╝
echo.

:: Muda para o diretório do projeto
pushd "%~dp0" || exit /b 1

:: ── Verifica Python ─────────────────────────────────────────────────────────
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

:: ── Verifica dependências ────────────────────────────────────────────────────
echo  Verificando dependencias...
python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo  [ERRO] Falha ao preparar as dependencias.
    pause
    exit /b 1
)

:: ── Inicia servidor ──────────────────────────────────────────────────────────
echo  Iniciando RevivaX...
echo  O navegador sera aberto automaticamente em instantes.
echo.
echo  Para encerrar, feche esta janela ou pressione Ctrl+C.
echo.

python main.py
set "REVIVAX_EXIT_CODE=%errorlevel%"

:: ── Pausa ao sair ────────────────────────────────────────────────────────────
echo.
echo  RevivaX encerrado.
pause
exit /b %REVIVAX_EXIT_CODE%
