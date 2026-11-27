#!/usr/bin/env python3
"""Jarvis v1 — servidor local para Esteban.

Solo usa la librería estándar de Python para el servidor. Las voces son
opcionales: edge-tts (TTS) y faster-whisper (STT) se instalan con
requirements.txt. Sin ellas, el navegador usa Web Speech API.
Sin GEMINI_API_KEY, Jarvis responde con sus respuestas locales (agents.json).
Nunca pongas claves en este archivo: usa el archivo .env (ver .env.example).
"""
import hashlib
import json
import mimetypes
import os
import re
import tempfile
import unicodedata
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
PORT = int(os.environ.get("JARVIS_PORT", "8765"))
DEFAULT_VOICE = os.environ.get("JARVIS_VOICE", "es-MX-JorgeNeural")
MAX_STT_BYTES = 25 * 1024 * 1024
MAX_TTS_CHARS = 1000

# --- cargar .env si existe (sin dependencias) --------------------------------
_env_file = BASE_DIR / ".env"
if _env_file.exists():
    for line in _env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

# --- agentes ------------------------------------------------------------------
with open(BASE_DIR / "agents.json", encoding="utf-8") as f:
    _registry = json.load(f)
AGENTS = {a["id"]: a for a in _registry["agents"]}
DEFAULT_AGENT = _registry.get("default_agent", "general")

# --- estado perezoso de voz -----------------------------------------------------
_tts_checked = False
_tts_ok = False
_stt_checked = False
_stt_ok = False
_stt_model = None


def tts_available():
    global _tts_checked, _tts_ok
    if not _tts_checked:
        try:
            import edge_tts  # noqa: F401
            _tts_ok = True
        except Exception:
            _tts_ok = False
        _tts_checked = True
    return _tts_ok


def stt_available():
    global _stt_checked, _stt_ok
    if not _stt_checked:
        try:
            import faster_whisper  # noqa: F401
            _stt_ok = True
        except Exception:
            _stt_ok = False
        _stt_checked = True
    return _stt_ok


def gemini_available():
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


# --- router ---------------------------------------------------------------------
def _norm(text):
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower()


def route_agent(message, wanted=None):
    """Devuelve el id del agente que debe responder."""
    if wanted and wanted in AGENTS:
        return wanted
    text = _norm(message)
    best_id = DEFAULT_AGENT
    best_score = 0
    for agent in _registry["agents"]:
        if agent["id"] == DEFAULT_AGENT:
            continue
        score = 0
        for kw in agent.get("keywords", []):
            if _norm(kw) and _norm(kw) in text:
                score += 1
        if score > best_score:
            best_score = score
            best_id = agent["id"]
    return best_id


_GREETINGS = ("hola", "buenas", "que onda", "qué onda", "hey", "buenos dias",
              "buenas tardes", "buenas noches", "que tal", "qué tal")


def local_reply(agent_id, message):
    """Respuesta local (sin IA externa) del agente."""
    agent = AGENTS[agent_id]
    text = _norm(message)
    if any(g in text for g in _GREETINGS):
        return agent.get("greeting", agent["fallback"][0])
    if agent_id == "ventas" and ("precio" in text or "cuesta" in text
                                 or "cuanto" in text or "cobras" in text):
        return agent["fallback"][1]
    fallbacks = agent["fallback"]
    idx = int(hashlib.md5(message.encode("utf-8")).hexdigest(), 16) % len(fallbacks)
    return fallbacks[idx]


def gemini_reply(agent_id, message):
    """Respuesta con Gemini (solo si hay GEMINI_API_KEY). None si falla."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    agent = AGENTS[agent_id]
    payload = {
        "system_instruction": {"parts": [{"text": agent["system_prompt"]}]},
        "contents": [{"parts": [{"text": message}]}],
        "generationConfig": {"maxOutputTokens": 300, "temperature": 0.7},
    }
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           "gemini-2.5-flash:generateContent?key=" + key)
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as exc:  # noqa: BLE001 - si Gemini falla, cae a local
        print(f"[gemini] error: {exc}")
        return None


# --- voz ------------------------------------------------------------------------
def synthesize(text, voice):
    """Genera mp3 con edge-tts. Devuelve bytes o None si no está instalado."""
    import edge_tts
    import asyncio

    async def _run():
        communicate = edge_tts.Communicate(text, voice)
        tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        tmp.close()
        await communicate.save(tmp.name)
        return Path(tmp.name).read_bytes()

    loop = asyncio.new_event_loop()
    try:
        audio = loop.run_until_complete(_run())
    finally:
        loop.close()
    return audio


def get_stt_model():
    global _stt_model
    if _stt_model is None:
        from faster_whisper import WhisperModel
        # base en español es el equilibrio entre calidad y peso (~145 MB,
        # se descarga solo la primera vez). En conexiones lentas se puede
        # poner JARVIS_STT_MODEL=tiny (~75 MB, menos preciso).
        # Si el valor es una ruta local (contiene /), se usa ese modelo
        # ya descargado sin pasar por Hugging Face.
        model_name = os.environ.get("JARVIS_STT_MODEL", "base")
        _stt_model = WhisperModel(model_name, device="cpu", compute_type="int8")
    return _stt_model


def transcribe(path):
    model = get_stt_model()
    segments, _info = model.transcribe(str(path), language="es", beam_size=5)
    return " ".join(s.text.strip() for s in segments).strip()


# --- servidor HTTP ----------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: D102
        print(f"[{self.address_string()}] {fmt % args}")

    # -- utilidades --
    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    # -- GET --
    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            return self._send_json({"ok": True, "version": VERSION})
        if path == "/api/status":
            return self._send_json({
                "version": VERSION,
                "tts": tts_available(),
                "stt": stt_available(),
                "gemini": gemini_available(),
                "voice": DEFAULT_VOICE,
            })
        if path == "/api/agents":
            return self._send_json({"agents": [
                {"id": a["id"], "name": a["name"], "role": a["role"],
                 "style": a["style"]}
                for a in _registry["agents"]
            ]})
        # archivos estáticos de web/
        if path in ("/", "/index.html"):
            target = WEB_DIR / "index.html"
        elif path in ("/holo", "/holo.html"):
            target = WEB_DIR / "holo.html"
        else:
            target = (WEB_DIR / path.lstrip("/")).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())):
                return self._send_json({"error": "no permitido"}, 403)
        if target.is_file():
            ctype, _ = mimetypes.guess_type(str(target))
            return self._send_bytes(
                target.read_bytes(), ctype or "application/octet-stream")
        return self._send_json({"error": "no encontrado"}, 404)

    # -- POST --
    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/chat":
            data = self._read_json()
            message = str(data.get("message", "")).strip()
            if not message:
                return self._send_json({"error": "mensaje vacío"}, 400)
            agent_id = route_agent(message, data.get("agent"))
            reply = gemini_reply(agent_id, message)
            source = "gemini"
            if reply is None:
                reply = local_reply(agent_id, message)
                source = "local"
            return self._send_json(
                {"agent": agent_id, "reply": reply, "source": source})
        if path == "/api/tts":
            data = self._read_json()
            text = str(data.get("text", "")).strip()[:MAX_TTS_CHARS]
            if not text:
                return self._send_json({"error": "texto vacío"}, 400)
            voice = str(data.get("voice") or DEFAULT_VOICE)
            if not tts_available():
                return self._send_json(
                    {"error": "edge-tts no instalado",
                     "fallback": "speechSynthesis"}, 503)
            try:
                audio = synthesize(text, voice)
            except Exception as exc:  # noqa: BLE001
                print(f"[tts] error: {exc}")
                return self._send_json(
                    {"error": "no se pudo generar el audio",
                     "fallback": "speechSynthesis"}, 503)
            return self._send_bytes(audio, "audio/mpeg")
        if path == "/api/stt":
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_STT_BYTES:
                return self._send_json({"error": "audio inválido"}, 400)
            if not stt_available():
                return self._send_json(
                    {"error": "faster-whisper no instalado",
                     "fallback": "SpeechRecognition"}, 503)
            ctype = self.headers.get("Content-Type", "")
            suffix = ".webm"
            if "mp3" in ctype or "mpeg" in ctype:
                suffix = ".mp3"
            elif "wav" in ctype:
                suffix = ".wav"
            elif "ogg" in ctype:
                suffix = ".ogg"
            body = self.rfile.read(length)
            tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
            try:
                tmp.write(body)
                tmp.close()
                text = transcribe(tmp.name)
            except Exception as exc:  # noqa: BLE001
                print(f"[stt] error: {exc}")
                return self._send_json(
                    {"error": "no se pudo transcribir"}, 500)
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass
            return self._send_json({"text": text})
        return self._send_json({"error": "no encontrado"}, 404)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Jarvis v1 corriendo en http://127.0.0.1:{PORT}/")
    print(f"TTS (edge-tts): {'sí' if tts_available() else 'no instalado'}")
    print(f"STT (faster-whisper): {'sí' if stt_available() else 'no instalado'}")
    print(f"Gemini: {'sí' if gemini_available() else 'no (respuestas locales)'}")
    print("Para apagarlo: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nJarvis apagado. Hasta luego, Esteban.")


if __name__ == "__main__":
    main()
