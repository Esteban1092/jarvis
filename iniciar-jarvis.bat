@echo off
chcp 65001 >nul
title Jarvis v1
cd /d "%~dp0"
echo ========================================
echo  JARVIS v1 - Asistente de voz en espanol
echo ========================================
echo.
where python >nul 2>nul
if errorlevel 1 (
  echo No se encontro Python en esta computadora.
  echo.
  echo Instalalo asi:
  echo  1. Abre https://www.python.org/downloads/
  echo  2. Descarga Python 3.11 o mas nuevo
  echo  3. Al instalar, marca la casilla "Add python.exe to PATH"
  echo  4. Vuelve a hacer doble clic en este archivo
  echo.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creando entorno virtual (solo la primera vez)...
  python -m venv .venv
)
call .venv\Scripts\activate.bat
echo Instalando dependencias de voz (solo la primera vez tarda)...
python -m pip install --upgrade pip >nul 2>nul
pip install -r requirements.txt
echo.
echo Abriendo Jarvis en tu navegador...
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8765/"
echo.
echo Jarvis esta corriendo. Para apagarlo, cierra esta ventana con Ctrl+C.
python -u server.py
pause
