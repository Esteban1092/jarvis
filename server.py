#!/usr/bin/env python3
"""Jarvis v1 — servidor local para Esteban.

Solo usa la librería estándar de Python para el servidor. Las voces son
opcionales: edge-tts (TTS) y faster-whisper (STT) se instalan con
requirements.txt. Sin ellas, el navegador usa Web Speech API.
Sin GEMINI_API_KEY, Jarvis responde con sus respuestas locales (agents.json).
Nunca pongas claves en este archivo: usa el archivo .env (ver .env.example).
"""
import hashlib
import html
import json
import mimetypes
import os
import re
import socket
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.2.0"
BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
PORT = int(os.environ.get("PORT", os.environ.get("JARVIS_PORT", "8765")))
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
        # Se normalizan y se quitan duplicados: "cuánto" y "cuanto" son
        # la misma palabra y no deben contar dos veces.
        for kw in {_norm(k) for k in agent.get("keywords", [])}:
            if kw and kw in text:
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


# --- búsqueda en internet (sin claves, solo librería estándar) ------------------
_DDG_URL = "https://lite.duckduckgo.com/lite/?q="
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0 Safari/537.36"}
# Palabras que delatan una pregunta para internet (ya normalizadas, sin
# acentos). Solo se usan cuando el agente es General: las preguntas de
# Ventas, Finanzas, Agenda o Sarita nunca se mandan a buscar.
_SEARCH_WORDS = ("que es", "que son", "quien es", "quien", "cuando",
                 "donde", "por que", "cuanto cuesta", "precio de",
                 "noticias", "clima", "que significa", "quien gano",
                 "resultado", "cuanto vale", "donde queda", "donde esta")


def _wikipedia_search(query, count=5):
    """Respaldo: busca en Wikipedia en español."""
    try:
        url = ("https://es.wikipedia.org/w/api.php?action=query&list=search"
               "&srsearch=" + urllib.parse.quote(query) +
               "&srlimit=" + str(count) + "&format=json")
        req = urllib.request.Request(url, headers=_UA, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        out = []
        for item in data.get("query", {}).get("search", []):
            title = item.get("title", "")
            out.append({
                "title": title,
                "snippet": re.sub(r"<[^>]+>", "",
                                  item.get("snippet", "")).strip(),
                "url": ("https://es.wikipedia.org/wiki/" +
                        urllib.parse.quote(title.replace(" ", "_"))),
            })
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[wiki] error: {exc}")
        return []


def _ddg_lite_search(query, count=5):
    """Resultados web de DuckDuckGo lite (sin clave)."""
    results = []
    try:
        req = urllib.request.Request(
            _DDG_URL + urllib.parse.quote(query),
            headers=_UA, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode("utf-8", "ignore")
        for m in re.finditer(
                r'class="result-link" href="([^"]+)"[^>]*>(.*?)</a>',
                page, re.S):
            url = html.unescape(m.group(1)).strip()
            title = re.sub(r"<[^>]+>", "",
                           html.unescape(m.group(2))).strip()
            if not title or not url:
                continue
            results.append({"title": title, "snippet": "", "url": url})
            if len(results) >= count:
                break
        snippets = re.findall(
            r'class="result-snippet"[^>]*>(.*?)</td>', page, re.S)
        for i, s in enumerate(snippets):
            if i < len(results):
                results[i]["snippet"] = re.sub(
                    r"<[^>]+>", "", html.unescape(s)).strip()
    except Exception as exc:  # noqa: BLE001
        print(f"[web] error: {exc}")
    return results


def _ddg_instant_answer(query, count=5):
    """Respuestas directas de DuckDuckGo (resumen + temas relacionados)."""
    try:
        url = ("https://api.duckduckgo.com/?q=" +
               urllib.parse.quote(query) +
               "&format=json&no_html=1&skip_disambig=1")
        req = urllib.request.Request(url, headers=_UA, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        out = []
        if data.get("AbstractText"):
            out.append({"title": data.get("Heading") or query,
                        "snippet": data["AbstractText"],
                        "url": data.get("AbstractURL", "")})
        for item in data.get("RelatedTopics") or []:
            if "Text" in item and item.get("FirstURL"):
                text = item["Text"]
                out.append({"title": text.split(" - ")[0][:80],
                            "snippet": text,
                            "url": item["FirstURL"]})
            if len(out) >= count:
                break
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[ddg-api] error: {exc}")
        return []


def web_search(query, count=5):
    """Busca en internet y devuelve [{title, snippet, url}].
    Prueba en orden: DuckDuckGo lite, respuestas directas de DuckDuckGo
    y Wikipedia. Sin claves ni dependencias."""
    results = _ddg_lite_search(query, count)
    if not results:
        results = _ddg_instant_answer(query, count)
    if not results:
        results = _wikipedia_search(query, count)
    return results


def _clean_search_query(message):
    """Quita las muletillas ("busca en internet", "quién es"...) y deja la
    consulta limpia para el buscador."""
    q = message.strip()
    for phrase in ("busca en internet", "buscar en internet",
                   "busca en google", "buscar en google",
                   "busca por internet", "busca", "buscar",
                   "en internet", "en google", "por internet",
                   "quién es", "quien es", "qué es", "que es",
                   "qué son", "que son", "qué significa", "que significa",
                   "quién fue", "quien fue", "dónde queda", "donde queda",
                   "dónde está", "donde esta", "cuándo es", "cuando es",
                   "cuánto cuesta", "cuanto cuesta", "cuánto vale",
                   "cuanto vale", "precio de", "dónde", "donde",
                   "cuándo", "cuando", "cómo", "como"):
        q = re.sub(r"(?i)\b" + re.escape(phrase) + r"\b", " ", q)
    q = re.sub(r"\s+", " ", q).strip(" ¿?¡!.,")
    return q or message.strip()


def needs_search(message, agent_id):
    """¿Esto se responde mejor buscando en internet?"""
    text = _norm(message)
    if ("busca" in text or "buscar" in text or "google" in text
            or "internet" in text):
        return True
    if agent_id != "general":
        return False
    return any(w in text for w in _SEARCH_WORDS)


def format_search_reply(results, query):
    """Respuesta local con resultados de internet (sin Gemini)."""
    lines = [f"Esto encontré en internet sobre “{query}”:"]
    for r in results[:4]:
        line = f"• {r['title']}"
        if r.get("snippet"):
            line += f" — {r['snippet']}"
        lines.append(line)
    lines.append("Si quieres, dime cuál abro y te lo leo completo.")
    return "\n".join(lines)


def gemini_reply(agent_id, message, context=None):
    """Respuesta con Gemini (solo si hay GEMINI_API_KEY). None si falla.
    Si hay context (resultados de internet), se le pasan a Gemini para que
    responda con información actual y no invente."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    agent = AGENTS[agent_id]
    full = message
    if context:
        full += ("\n\nInformación actual de internet (úsala para responder "
                 "y no inventes datos; si algo no está ahí, dilo):\n"
                 + context)
    payload = {
        "system_instruction": {"parts": [{"text": agent["system_prompt"]}]},
        "contents": [{"parts": [{"text": full}]}],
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


def gemini_image(prompt):
    """Genera una imagen con Gemini (gemini-2.5-flash-image).
    Devuelve el data URI de la imagen o None si no hay clave o falla."""
    import base64
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"]},
    }
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           "gemini-2.5-flash-image:generateContent?key=" + key)
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.load(resp)
        for part in data["candidates"][0]["content"]["parts"]:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                mime = inline.get("mimeType", "image/png")
                raw = base64.b64decode(inline["data"])
                return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"[gemini-image] error: {exc}")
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
                "web_search": True,
                "images": gemini_available(),
                "voice": DEFAULT_VOICE,
            })
        if path == "/api/agents":
            return self._send_json({"agents": [
                {"id": a["id"], "name": a["name"], "role": a["role"],
                 "style": a["style"]}
                for a in _registry["agents"]
            ]})
        if path == "/api/search":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            query = urllib.parse.parse_qs(qs).get("q", [""])[0].strip()
            if not query:
                return self._send_json({"error": "falta ?q="}, 400)
            return self._send_json(
                {"query": query, "results": web_search(query)})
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
            reply = None
            source = "local"
            if needs_search(message, agent_id):
                query = _clean_search_query(message)
                results = web_search(query)
                if results:
                    context = "\n".join(
                        f"- {r['title']}: {r.get('snippet', '')} "
                        f"({r['url']})" for r in results[:5])
                    reply = gemini_reply(agent_id, message, context)
                    if reply is not None:
                        source = "web+gemini"
                    else:
                        reply = format_search_reply(results, query)
                        source = "web"
                else:
                    reply = ("Busqué en internet pero no pude cargar los "
                             "resultados desde esta red. Revisa que la PC "
                             "tenga internet y vuelve a intentarlo.")
                    source = "web-error"
            if reply is None:
                reply = gemini_reply(agent_id, message)
                source = "gemini"
                if reply is None:
                    reply = local_reply(agent_id, message)
                    source = "local"
            return self._send_json(
                {"agent": agent_id, "reply": reply, "source": source})
        if path == "/api/image":
            data = self._read_json()
            prompt = str(data.get("prompt", "")).strip()
            if not prompt:
                return self._send_json({"error": "describe la imagen"}, 400)
            if not gemini_available():
                return self._send_json({
                    "error": ("imágenes no disponibles: falta la clave de "
                              "Gemini en el servidor (GEMINI_API_KEY)"),
                    "needs_key": True}, 503)
            image = gemini_image(prompt)
            if image is None:
                return self._send_json(
                    {"error": "no se pudo generar la imagen, inténtalo de nuevo"}, 502)
            return self._send_json({"ok": True, "image": image, "prompt": prompt})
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


def _lan_ip():
    """IP de la PC en la red local (para abrir Jarvis desde el teléfono)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Jarvis v{VERSION} corriendo en http://127.0.0.1:{PORT}/")
    print(f"Desde tu teléfono (misma Wi-Fi): http://{_lan_ip()}:{PORT}/")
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
