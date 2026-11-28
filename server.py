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
import secrets
import socket
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.4.0"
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

# --- skills (manuales de Bro: 301 SKILL.md en skills/) -------------------------
SKILLS_DIR = BASE_DIR / "skills"
_SKILL_INDEX = []


def _skill_description(text):
    """Descripción corta de un SKILL.md: frontmatter o primer párrafo."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            m = re.match(r"description:\s*[\"']?(.*?)[\"']?\s*$", line)
            if m and m.group(1).strip():
                return m.group(1).strip()[:200]
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line == "---":
            continue
        line = re.sub(r"^[-*]\s+", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = line.replace("`", "")
        if line:
            return line[:200]
    return ""


def _load_skills():
    """Índice de skills. En la nube se lee skills.json (un solo archivo
    generado desde skills/*.md); en local se escanean los .md."""
    bundle = BASE_DIR / "skills.json"
    if bundle.exists():
        try:
            data = json.loads(bundle.read_text(encoding="utf-8"))
            return [{
                "name": s["name"], "group": s["group"],
                "description": s.get("description", ""),
                "content": s.get("content", ""),
            } for s in data.get("skills", [])]
        except Exception as exc:  # noqa: BLE001
            print(f"[skills] no se pudo leer skills.json: {exc}")
    index = []
    if not SKILLS_DIR.exists():
        return index
    for group_dir in sorted(SKILLS_DIR.iterdir()):
        if not group_dir.is_dir():
            continue
        for path in sorted(group_dir.glob("*.md")):
            try:
                text = path.read_text(encoding="utf-8")
            except Exception:
                continue
            index.append({
                "name": path.stem,
                "group": group_dir.name,
                "description": _skill_description(text),
                "path": path,
            })
    return index


def _skill_text(skill):
    """Texto completo de una skill (del bundle o del archivo .md)."""
    if skill.get("content"):
        return skill["content"]
    try:
        return skill["path"].read_text(encoding="utf-8")
    except Exception:
        return ""


_SKILL_INDEX = _load_skills()
print(f"[skills] {len(_SKILL_INDEX)} skills cargadas")


def find_skill(name):
    wanted = (name or "").strip().replace("_", "-")
    for skill in _SKILL_INDEX:
        if skill["name"].replace("_", "-") == wanted:
            return skill
    return None


# Palabras en español que apuntan a una skill (Esteban habla español y
# las skills están en inglés).
_SKILL_ALIASES = {
    "vuelo": "flight-booking", "vuelos": "flight-booking",
    "avion": "flight-booking", "aerolinea": "flight-booking",
    "hotel": "hotel-booking", "hoteles": "hotel-booking",
    "hospedaje": "hotel-booking",
    "viaje": "trip-planning", "viajes": "trip-planning",
    "viajar": "trip-planning", "vacaciones": "trip-planning",
    "restaurante": "restaurant-reservations",
    "mesa": "restaurant-reservations",
    "reservar": "restaurant-reservations",
    "comprar": "shopping", "compra": "shopping",
    "tienda": "shopping", "producto": "shopping",
    "regalo": "shopping", "regalos": "shopping",
    "super": "groceries", "despensa": "groceries",
    "musica": "music-discovery", "cancion": "music-discovery",
    "playlist": "music-discovery",
    "correo": "email-management", "email": "email-management",
    "gmail": "email-management",
    "calendario": "scheduling", "cita": "scheduling",
    "documento": "documents", "presentacion": "documents",
    "presupuesto": "financial-planning", "deudas": "financial-planning",
    "finanzas": "financial-planning",
    "salud": "health-review", "doctor": "health-review",
    "ejercicio": "fitness-tracking", "gym": "fitness-tracking",
    "entrenamiento": "fitness-tracking",
    "evento": "event-tickets", "concierto": "event-tickets",
    "boletos": "event-tickets",
    "casa": "home-control", "luces": "home-control",
    "podcast": "generate_podcast",
    "ropa": "style-tryon", "zapatos": "style-tryon",
    "probarme": "style-tryon",
    "lugar": "place-discovery", "cafe": "place-discovery",
    "parque": "place-discovery",
    "rastrear": "flight-tracking",
}

_STOPWORDS = {"para", "como", "cuando", "donde", "este", "esta",
              "esto", "esas", "esos", "hacer", "quiero",
              "puedes", "tienes", "sobre", "entre", "desde",
              "hasta", "tengo", "haber", "ser", "estar"}


def match_skills(message, limit=2):
    """Skills que encajan con el mensaje (alias en español o palabras
    en inglés del nombre/descripción). Devuelve lista de índices."""
    text = _norm(message)
    words = [w for w in re.findall(r"[a-z0-9]+", text)
             if len(w) >= 4 and w not in _STOPWORDS]
    picked = []
    for word in words:
        target = _SKILL_ALIASES.get(word)
        if target:
            skill = find_skill(target)
            if skill and skill not in picked:
                picked.append(skill)
    if picked:
        return picked[:limit]
    scored = []
    for skill in _SKILL_INDEX:
        name_words = skill["name"].replace("-", " ").replace("_", " ").split()
        desc_words = re.findall(r"[a-z0-9]+", _norm(skill["description"]))
        score = 0
        for word in set(words):
            if word in name_words:
                score += 3
            elif word in desc_words:
                score += 1
        if score >= 4:
            scored.append((score, skill))
    scored.sort(key=lambda item: -item[0])
    return [skill for _score, skill in scored[:limit]]


# --- Google (Gmail + Calendario, solo lectura, con OAuth) ----------------------
# Jarvis se conecta a la cuenta de Google de Esteban con OAuth 2.0. Las
# credenciales del cliente (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET) viven
# en variables de entorno (Render > Environment), nunca en este archivo.
# Los tokens del usuario se guardan en tokens.json (disco efímero de
# Render: si se redepliega se pierde y hay que volver a conectar).
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly "
                 "https://www.googleapis.com/auth/calendar.readonly")
TOKENS_FILE = BASE_DIR / "tokens.json"


def _google_redirect_uri(host):
    """URI de callback: en Render es la URL pública; en local, localhost."""
    if host and "onrender.com" in host:
        return "https://jarvis-0eit.onrender.com/auth/google/callback"
    return f"http://{host or '127.0.0.1:8765'}/auth/google/callback"


def _google_client():
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    return client_id, client_secret


def _load_tokens():
    try:
        return json.loads(TOKENS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_tokens(tokens):
    TOKENS_FILE.write_text(json.dumps(tokens), encoding="utf-8")


def _google_refresh(tokens):
    """Renueva el access token con el refresh token. True si quedó bien."""
    client_id, client_secret = _google_client()
    refresh = tokens.get("refresh_token", "")
    if not client_id or not client_secret or not refresh:
        return False
    payload = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        GOOGLE_TOKEN_URL, data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        tokens["access_token"] = data["access_token"]
        tokens["expires_at"] = (int(time.time())
                                + int(data.get("expires_in", 3600)))
        _save_tokens(tokens)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[google] refresh error: {exc}")
        return False


def _google_access_token():
    """Access token válido o None (sin conectar o sin poder renovar)."""
    tokens = _load_tokens()
    if not tokens.get("access_token"):
        return None
    if tokens.get("expires_at", 0) <= int(time.time()) + 60:
        if not _google_refresh(tokens):
            return None
    return _load_tokens().get("access_token")


def google_connected():
    tokens = _load_tokens()
    return bool(tokens.get("refresh_token"))


def _google_api_get(url):
    """GET a una API de Google con el token. Devuelve dict o None."""
    token = _google_access_token()
    if not token:
        return None
    req = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + token}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            tokens = _load_tokens()
            if _google_refresh(tokens):
                return _google_api_get(url)
        print(f"[google] api error: {exc}")
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"[google] api error: {exc}")
        return None


def gmail_recent(count=5):
    """Últimos correos: [{from, subject, snippet}]."""
    data = _google_api_get(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        f"?maxResults={count}")
    if not data:
        return None
    out = []
    for msg in data.get("messages", [])[:count]:
        detail = _google_api_get(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/"
            + msg["id"]
            + "?format=metadata&metadataHeaders=From&metadataHeaders=Subject")
        if not detail:
            continue
        headers = {h["name"]: h["value"]
                   for h in detail.get("payload", {}).get("headers", [])}
        out.append({
            "from": headers.get("From", ""),
            "subject": headers.get("Subject", "(sin asunto)"),
            "snippet": detail.get("snippet", ""),
        })
    return out


def calendar_upcoming(count=5):
    """Próximos eventos: [{summary, start}]."""
    import datetime
    now = datetime.datetime.now(
        datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = _google_api_get(
        "https://www.googleapis.com/calendar/v3/calendars/primary/events"
        f"?timeMin={urllib.parse.quote(now)}&maxResults={count}"
        "&singleEvents=true&orderBy=startTime")
    if not data:
        return None
    out = []
    for ev in data.get("items", [])[:count]:
        start = ev.get("start", {})
        out.append({
            "summary": ev.get("summary", "(sin título)"),
            "start": start.get("dateTime", start.get("date", "")),
        })
    return out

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


def gemini_reply(agent_id, message, context=None, skill_context=None):
    """Respuesta con Gemini (solo si hay GEMINI_API_KEY). None si falla.
    Si hay context (resultados de internet), se le pasan a Gemini para que
    responda con información actual y no invente. Si hay skill_context
    (manuales de skills), se le pasan para que siga esos pasos."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    agent = AGENTS[agent_id]
    full = message
    if context:
        full += ("\n\nInformación actual de internet (úsala para responder "
                 "y no inventes datos; si algo no está ahí, dilo):\n"
                 + context)
    if skill_context:
        full += ("\n\nGuías (skills) para responder: son manuales de cómo "
                 "hacer esta tarea. Síguelos para responder, sin recitarlos "
                 "tal cual:\n" + skill_context)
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
                "skills": len(_SKILL_INDEX),
                "google": google_connected(),
                "voice": DEFAULT_VOICE,
            })
        if path == "/api/agents":
            return self._send_json({"agents": [
                {"id": a["id"], "name": a["name"], "role": a["role"],
                 "style": a["style"]}
                for a in _registry["agents"]
            ]})
        if path == "/api/skills":
            return self._send_json({"skills": [
                {"name": s["name"], "group": s["group"],
                 "description": s["description"]}
                for s in _SKILL_INDEX
            ], "count": len(_SKILL_INDEX)})
        if path.startswith("/api/skills/"):
            name = urllib.parse.unquote(path[len("/api/skills/"):]).strip()
            skill = find_skill(name)
            if not skill:
                return self._send_json({"error": "skill no encontrada"}, 404)
            try:
                content = _skill_text(skill)[:30000]
            except Exception:
                content = ""
            return self._send_json({
                "name": skill["name"], "group": skill["group"],
                "description": skill["description"], "content": content})
        if path == "/api/search":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            query = urllib.parse.parse_qs(qs).get("q", [""])[0].strip()
            if not query:
                return self._send_json({"error": "falta ?q="}, 400)
            return self._send_json(
                {"query": query, "results": web_search(query)})
        if path == "/auth/google":
            client_id, _secret = _google_client()
            if not client_id:
                return self._send_json(
                    {"error": "falta GOOGLE_CLIENT_ID en el servidor"}, 503)
            host = self.headers.get("Host", "")
            params = urllib.parse.urlencode({
                "client_id": client_id,
                "redirect_uri": _google_redirect_uri(host),
                "response_type": "code",
                "scope": GOOGLE_SCOPES,
                "access_type": "offline",
                "prompt": "consent",
                "state": secrets.token_urlsafe(16),
            })
            self.send_response(302)
            self.send_header("Location", GOOGLE_AUTH_URL + "?" + params)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/auth/google/callback":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            args = urllib.parse.parse_qs(qs)
            code = (args.get("code") or [""])[0]
            error = (args.get("error") or [""])[0]
            if error or not code:
                return self._send_json(
                    {"error": "Google no autorizó la conexión"}, 400)
            client_id, client_secret = _google_client()
            host = self.headers.get("Host", "")
            payload = urllib.parse.urlencode({
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": _google_redirect_uri(host),
                "grant_type": "authorization_code",
            }).encode("utf-8")
            req = urllib.request.Request(
                GOOGLE_TOKEN_URL, data=payload,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    tokens = json.load(resp)
            except Exception as exc:  # noqa: BLE001
                print(f"[google] token error: {exc}")
                return self._send_json(
                    {"error": "no se pudo completar la conexión"}, 502)
            tokens["expires_at"] = (int(time.time())
                                    + int(tokens.get("expires_in", 3600)))
            _save_tokens(tokens)
            self.send_response(302)
            self.send_header("Location", "/?google=connected")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/google/status":
            info = {"connected": google_connected()}
            if info["connected"]:
                user = _google_api_get(GOOGLE_USERINFO_URL)
                if user:
                    info["email"] = user.get("email", "")
            return self._send_json(info)
        if path == "/api/gmail":
            if not google_connected():
                return self._send_json(
                    {"error": "Google no conectado",
                     "connect": "/auth/google"}, 503)
            emails = gmail_recent()
            if emails is None:
                return self._send_json(
                    {"error": "no se pudo leer el correo"}, 502)
            return self._send_json({"emails": emails})
        if path == "/api/calendar":
            if not google_connected():
                return self._send_json(
                    {"error": "Google no conectado",
                     "connect": "/auth/google"}, 503)
            events = calendar_upcoming()
            if events is None:
                return self._send_json(
                    {"error": "no se pudo leer el calendario"}, 502)
            return self._send_json({"events": events})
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
            skills_used = []
            skill_context = None
            if data.get("skill"):
                skill = find_skill(str(data.get("skill")))
                if skill:
                    skills_used = [skill]
            else:
                skills_used = match_skills(message)
            if skills_used and gemini_available():
                parts = []
                for s in skills_used:
                    text = _skill_text(s)[:4000]
                    if text:
                        parts.append(f"Skill “{s['name']}”:\n{text}")
                if parts:
                    skill_context = "\n\n".join(parts)
            if needs_search(message, agent_id):
                query = _clean_search_query(message)
                results = web_search(query)
                if results:
                    context = "\n".join(
                        f"- {r['title']}: {r.get('snippet', '')} "
                        f"({r['url']})" for r in results[:5])
                    reply = gemini_reply(agent_id, message, context,
                                         skill_context)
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
                reply = gemini_reply(agent_id, message, None, skill_context)
                source = "gemini"
                if reply is None:
                    reply = local_reply(agent_id, message)
                    source = "local"
            return self._send_json(
                {"agent": agent_id, "reply": reply, "source": source,
                 "skills": [s["name"] for s in skills_used]})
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
    print(f"Skills: {len(_SKILL_INDEX)} cargadas")
    print("Para apagarlo: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nJarvis apagado. Hasta luego, Esteban.")


if __name__ == "__main__":
    main()
