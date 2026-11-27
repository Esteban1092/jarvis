#!/usr/bin/env bash
# Jarvis v1 — arranque para Linux, macOS y Codespaces
set -e
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Falta Python 3. Instálalo y vuelve a correr este archivo."
  exit 1
fi
if [ ! -d .venv ]; then
  echo "Creando entorno virtual (solo la primera vez)..."
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
echo "Instalando dependencias de voz (solo la primera vez tarda)..."
pip install -r requirements.txt
echo "Abriendo Jarvis en tu navegador..."
(sleep 2; xdg-open http://127.0.0.1:8765/ 2>/dev/null || open http://127.0.0.1:8765/ 2>/dev/null || true) &
echo "Jarvis está corriendo en http://127.0.0.1:8765/ — Ctrl+C para apagarlo."
python3 -u server.py
