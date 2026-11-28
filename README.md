# Jarvis v1.4 — asistente de voz en español

Jarvis es el asistente personal de Esteban: habla en español, escucha por voz,
tiene varios agentes (Ventas, Agenda, Sarita, Finanzas y General) y un modo
holograma para pirámide casera. Funciona en su computadora con Windows y en
GitHub Codespaces.

> **Nota:** este repo ya existía con un intento viejo (abril-mayo 2026, carpetas
> `frontend/` y `backend/`) que pedía MongoDB y claves de servicios externos.
> La v1 vive en la raíz del repo (`server.py`, `web/`, `agents.json`) y **no usa
> esas carpetas**. No se borraron por precaución.

## Qué tiene la v1.4

- **Google (v1.4)**: Jarvis se conecta a la cuenta de Google de Esteban con OAuth 2.0 (solo lectura) y lee su Gmail y su Calendario. En el HUD, sección Conexiones, botón "Conectar Google" que abre /auth/google; al autorizar, guarda los tokens en tokens.json y muestra los últimos correos y los próximos eventos. Endpoints GET /auth/google, /auth/google/callback, /api/google/status, /api/gmail y /api/calendar; /api/status muestra "google". Requiere las variables GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET en Render (cliente OAuth "Jarvis" en Google Cloud, redirect https://jarvis-0eit.onrender.com/auth/google/callback, scopes gmail.readonly y calendar.readonly). OJO: tokens.json vive en el disco efímero de Render — si se redepliega se pierde y hay que volver a conectar; nunca se sube al repo (está en .gitignore).

## Qué tiene la v1.3

- **Skills (v1.3)**: las 301 skills de Bro en `skills.json` (57 del sistema + 244 personalizadas, generadas desde `skills/*.md`, que es la fuente local y no se sube al repo). Jarvis las usa así: tú tocas una en la sección Skills y la usa en tu siguiente mensaje, o él elige sola según lo que le pidas (por ejemplo, "reserva un vuelo" usa flight-booking). Las skills son manuales de cómo hacer la tarea y solo funcionan con Gemini activo; Jarvis NO tiene las herramientas de Bro (Gmail, Calendario, navegador, pagos), así que te guía con los pasos pero no ejecuta esas acciones por ti. Endpoints GET /api/skills y GET /api/skills/<nombre>; /api/status muestra cuántas hay.

## Qué tiene la v1.2

- **Imágenes (v1.2)**: sección nueva en el HUD. Describe lo que quieres y Jarvis genera la imagen con Gemini (gemini-2.5-flash-image). Necesita GEMINI_API_KEY en el servidor; sin ella la sección avisa que falta la clave. Endpoint POST /api/image con {"prompt": "..."}.
- **Conexiones (v1.2)**: sección nueva con el estado real de cada servicio (cerebro Gemini, imágenes, búsqueda en internet, voz y reconocimiento) y enlaces rápidos a Gmail, Calendario, Drive, Spotify e Instagram. Esas cuentas viven en Bro (Muse); Jarvis solo las abre en tu navegador.
- **En la nube (v1.1.1)**: desplegado en Render como https://jarvis-0eit.onrender.com (plan Free, se duerme con la inactividad).

## Qué tiene la v1

- **HUD estilo Jarvis**: orbe animado, ondas de voz y chat, en español.
- **Voz**: escucha (STT) y responde hablando (TTS).
  - TTS con `edge-tts` (voz es-MX-JorgeNeural, gratis, sin clave; necesita internet).
  - STT con `faster-whisper` (modelo base, ~145 MB, se descarga solo la primera
    vez; funciona sin internet después de descargado).
  - Si el servidor no tiene voz instalada, el navegador usa Web Speech API
    (Chrome/Edge) como alternativa.
- **Detección de sonido**: por energía del micrófono + botón "Hablar".
  En la v1 **no hay palabra de activación real** ("Hey Jarvis") porque eso
  necesita un modelo de wake word de pago o entrenado. Está en el plan de la v2.
- **Agentes**: Ventas, Agenda, Sarita, Finanzas y General. El router manda cada
  mensaje al agente que toca según palabras clave. Cada agente tiene su rol, su
  forma de responder y sus datos (precios de webs, fechas de Nelo y DiDi, el
  regalo de Sarita).
- **Búsqueda en internet (v1.1)**: dile "busca en internet..." o pregúntale
  directo "qué es...", "quién es...", "cuánto cuesta..." y Jarvis busca en la
  web (DuckDuckGo + Wikipedia, sin claves) y te responde con lo que encontró.
  Si tienes Gemini, le pasa los resultados para que responda con datos
  actuales en vez de inventar. Las preguntas de Ventas, Finanzas, Agenda y
  Sarita nunca se van a buscar: se responden con tus datos.
- **Modo holograma**: vista de 4 cuadrantes (0°/90°/180°/270°) con fondo negro
  para pirámide holográfica casera (efecto Pepper's ghost). Ver `HARDWARE.md`.
- **Opcional**: si pones `GEMINI_API_KEY` en `.env`, las respuestas las genera
  Gemini (2.5 Flash). Sin clave, Jarvis responde con sus respuestas locales y
  funciona igual.

## Qué NO tiene la v1

- Palabra de activación real ("Hey Jarvis").
- Control de la casa, llamadas o mensajes de WhatsApp (eso es otro proyecto).
- Holograma real: el modo holograma es la ilusión Pepper's ghost.
- Conexión a Google Calendar o Gmail (la Agenda v1 solo responde con lo que
  sabe, no lee tu calendario real).

## Instalación en Windows (tu PC)

1. **Descarga el código**: en https://github.com/Esteban1092/jarvis pulsa el
   botón verde **Code → Download ZIP**, descomprímelo donde quieras (por
   ejemplo en `C:\jarvis`). O si tienes Git: `git clone https://github.com/Esteban1092/jarvis.git`.
2. **Instala Python** (solo si no lo tienes): abre https://www.python.org/downloads/,
   descarga Python 3.11 o más nuevo, y al instalar **marca la casilla
   "Add python.exe to PATH"**. Es gratis y no pide tarjeta.
3. **Doble clic en `iniciar-jarvis.bat`**. La primera vez tarda unos minutos:
   crea el entorno, instala las voces y abre Jarvis en tu navegador en
   `http://127.0.0.1:8765/`.
   **Desde tu teléfono (misma Wi-Fi)**: abre `http://IP-de-tu-PC:8765` — la IP
   te la muestra la ventana negra al arrancar ("Desde tu teléfono...").
4. Para usarlo después, solo vuelve a hacer doble clic en `iniciar-jarvis.bat`.
   Para apagarlo, cierra la ventana negra con Ctrl+C.
5. **Permiso de micrófono**: la primera vez el navegador te pedirá permiso
   para usar el micrófono. Acepta, si no, no te puede escuchar.

> La primera vez que uses la voz, se descarga el modelo de transcripción
> (~145 MB). Después ya funciona sin descargar nada. En una conexión lenta
> puedes usar el modelo pequeño: crea el archivo `.env` con la línea
> `JARVIS_STT_MODEL=tiny` antes de arrancar.

## Instalación en GitHub Codespaces

1. Abre https://github.com/Esteban1092/jarvis en tu navegador.
2. Pulsa el botón verde **Code → Codespaces → Create codespace on main**.
3. Espera a que se arme solo: instala las dependencias y arranca Jarvis.
4. Cuando esté listo, abre el puerto **8765** (te aparece una notificación).

> Si el Codespace te da un error de facturación, es el problema de pago que
> tiene la cuenta de GitHub. En ese caso usa la instalación de Windows de
> arriba, que no depende de GitHub.

## Cómo agregar un agente nuevo

1. Abre `agents.json`.
2. Copia el bloque de un agente y cambia `id`, `name`, `role`, `style`,
   `keywords` (palabras que activan a ese agente), `greeting` y `fallback`
   (respuestas locales).
3. Si usas Gemini, también pon su `system_prompt`.
4. Guarda y reinicia el servidor. El chip del agente nuevo aparece solo en el HUD.

## Cómo funciona la voz (resumen)

- **Hablar**: el botón "Hablar" graba mientras lo aprietas; al soltarlo manda
  el audio al servidor (`/api/stt`) o usa el reconocimiento del navegador.
- **Escuchar siempre**: el micrófono mide la energía del sonido; cuando
  detecta voz, graba solo, y cuando te callas ~1 segundo, manda el audio.
- **Responder hablando**: cada respuesta se genera en audio con `edge-tts` y
  se reproduce. Si no hay internet, usa la voz del navegador.
- **Si algo de voz falla**, Jarvis sigue funcionando con texto.

## Si algo falla

- **El modelo de voz tarda mucho en bajar**: usa el modelo pequeño. En el
  archivo `.env` pon la línea `JARVIS_STT_MODEL=tiny` y vuelve a arrancar.
  Es menos preciso, pero baja más rápido.
- **Jarvis no habla**: revisa que tengas internet (la voz del servidor se
  genera en línea). Sin internet, Jarvis usa la voz del navegador.
- **Jarvis no te escucha**: revisa el permiso de micrófono del navegador
  (candado al lado de la dirección → Micrófono → Permitir).
- **El puerto 8765 está ocupado**: otro programa ya usa ese puerto. Cierra el
  otro Jarvis o arranca con otro puerto: `JARVIS_PORT=8766 python server.py`
  (en Windows: `set JARVIS_PORT=8766` y luego `python server.py`).

## Seguridad

- **Nunca hay claves en el código.** La clave de Gemini (opcional) va en el
  archivo `.env`, que no se sube a GitHub (está en `.gitignore`).
- Copia `.env.example` como `.env` y pon ahí tu clave si la usas.
- El servidor escucha en tu red local (no solo en tu PC) para que puedas
  abrirlo desde tu teléfono con la misma Wi-Fi. No está expuesto a internet:
  solo quien esté en tu Wi-Fi puede abrirlo. Si no quieres eso, cambia
  `("0.0.0.0", PORT)` por `("127.0.0.1", PORT)` en `server.py`.

## Archivos

| Archivo | Qué es |
|---|---|
| `server.py` | El servidor (Python, solo librería estándar) |
| `web/index.html`, `web/styles.css`, `web/app.js` | El HUD |
| `web/holo.html` | El modo holograma |
| `agents.json` | El registro de agentes |
| `requirements.txt` | Dependencias de voz |
| `iniciar-jarvis.bat` | Arranque con doble clic en Windows |
| `iniciar-jarvis.sh` | Arranque en Linux/macOS/Codespaces |
| `.devcontainer/devcontainer.json` | Configuración de Codespaces |
| `HARDWARE.md` | Cómo hacer la pirámide y qué es un holograma real |
| `.env.example` | Ejemplo de configuración (sin claves) |
