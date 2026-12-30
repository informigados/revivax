@echo off
:: ═══════════════════════════════════════════════════════════════
::  RevivaX — Build do Executável (PyInstaller)
::  Gera o executável standalone em dist\RevivaX\RevivaX.exe
:: ═══════════════════════════════════════════════════════════════
setlocal
pushd "%~dp0" || exit /b 1
set "NO_PAUSE="
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"

echo.
echo  ╔══════════════════════════════════════════════════════╗
echo  ║         RevivaX — Gerando Executavel...             ║
echo  ╚══════════════════════════════════════════════════════╝
echo.

:: ── Verifica Python ──────────────────────────────────────────────
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo  [ERRO] Python nao encontrado. Instale antes de compilar.
    if not defined NO_PAUSE pause
    exit /b 1
)

echo  [1/3] Preparando dependencias...
python -m pip install --disable-pip-version-check -r requirements-dev.txt
if errorlevel 1 (
    echo  [ERRO] Falha ao preparar as dependencias.
    if not defined NO_PAUSE pause
    exit /b 1
)

echo  [2/3] Preparando o smartctl...
python scripts\prepare_smartctl.py
if errorlevel 1 (
    if not defined NO_PAUSE pause
    exit /b 1
)

echo  [3/3] Compilando... (pode levar alguns minutos)
echo.

:: ── PyInstaller: empacota usando a spec oficial ───────────────────
python -m PyInstaller --noconfirm --clean RevivaX.spec
set "REVIVAX_BUILD_EXIT_CODE=%errorlevel%"

if %REVIVAX_BUILD_EXIT_CODE% equ 0 (
    echo.
    echo  ╔══════════════════════════════════════════════════════╗
    echo  ║  [OK] Build concluido com sucesso!                  ║
    echo  ║                                                      ║
    echo  ║  Executavel: dist\RevivaX\RevivaX.exe               ║
    echo  ║  Manifesto: elevacao UAC habilitada                ║
    echo  ║                                                      ║
    echo  ║  OBSERVACOES:                                        ║
    echo  ║  - O smartctl.exe acompanha o pacote.               ║
    echo  ║  - Execute sempre como Administrador para            ║
    echo  ║    acessar discos fisicos                            ║
    echo  ╚══════════════════════════════════════════════════════╝
) else (
    echo.
    echo  [ERRO] Falha no build. Verifique os logs acima.
)

echo.
if not defined NO_PAUSE pause
exit /b %REVIVAX_BUILD_EXIT_CODE%
