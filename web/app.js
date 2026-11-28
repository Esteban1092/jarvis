/* Jarvis v1.2 — lógica del HUD.
   Contrato del servidor (mismo origen, puerto 8765):
   GET  /api/status  -> { tts, stt, gemini, version, images }
   GET  /api/agents  -> { agents: [{ id, name, ... }] }
   POST /api/chat    -> { agent, reply, source }
   POST /api/image   -> { ok, image } (data URI; 503 si falta la clave Gemini)
   POST /api/tts     -> audio/mpeg (503 si no está instalado)
   POST /api/stt     -> { text }    (503 si no está instalado)
   Sin librerías externas. Todo el texto en español.
*/
(function () {
  "use strict";

  var VOICE_NAME = "es-MX-JorgeNeural";
  var VAD_THRESHOLD = 0.06;      // energía RMS mínima para considerar voz
  var VAD_START_MS = 300;        // tiempo por encima del umbral para empezar
  var VAD_STOP_MS = 1200;        // tiempo por debajo del umbral para parar

  var FALLBACK_AGENTS = [
    { id: "ventas", name: "Ventas" },
    { id: "agenda", name: "Agenda" },
    { id: "sarita", name: "Sarita" },
    { id: "finanzas", name: "Finanzas" }
  ];

  // Elementos
  var orb = document.getElementById("orb");
  var orbLabel = document.getElementById("orb-label");
  var statusLine = document.getElementById("statusLine");
  var chatLog = document.getElementById("chatLog");
  var chatForm = document.getElementById("chatForm");
  var chatInput = document.getElementById("chatInput");
  var talkBtn = document.getElementById("talkBtn");
  var alwaysListenToggle = document.getElementById("alwaysListenToggle");
  var voiceToggle = document.getElementById("voiceToggle");
  var agentChips = document.getElementById("agentChips");
  var waveCanvas = document.getElementById("waveCanvas");
  var waveCtx = waveCanvas.getContext("2d");
  var energyMeter = document.getElementById("energyMeter");
  var energyValue = document.getElementById("energyValue");

  // Estado
  var serverStatus = { tts: false, stt: false, gemini: false, web_search: false, images: false, version: "1.2.0" };
  var selectedAgent = null; // null = el servidor enruta solo
  var voiceEnabled = true;
  var alwaysListening = false;
  var isSpeaking = false;
  var isThinking = false;

  // Audio / micrófono
  var audioCtx = null;
  var analyser = null;
  var micStream = null;
  var micSource = null;
  var mediaRecorder = null;
  var recordedChunks = [];
  var manualRecording = false;
  var vadRecording = false;
  var vadAboveSince = null;
  var vadBelowSince = null;
  var currentAudio = null; // Audio del TTS del servidor
  var waveTime = 0;
  var lastEnergy = 0;

  function setOrb(state, label) {
    orb.classList.remove("orb-idle", "orb-listening", "orb-speaking", "orb-thinking");
    orb.classList.add("orb-" + state);
    if (label) orbLabel.textContent = label;
  }

  function setOrbFromState() {
    if (isSpeaking) { setOrb("speaking", "Hablando"); return; }
    if (manualRecording || vadRecording) { setOrb("listening", "Escuchando"); return; }
    if (isThinking) { setOrb("thinking", "Pensando"); return; }
    setOrb("idle", alwaysListening ? "Escucha activa" : "En espera");
  }

  function addMessage(role, text, tag) {
    var div = document.createElement("div");
    var cls = role === "user" ? "message message-user"
      : role === "error" ? "message message-error"
      : "message message-jarvis";
    div.className = cls;
    var tagEl = document.createElement("span");
    tagEl.className = "message-tag";
    tagEl.textContent = tag || (role === "user" ? "Tú" : "Jarvis");
    var p = document.createElement("p");
    p.textContent = text;
    div.appendChild(tagEl);
    div.appendChild(p);
    chatLog.appendChild(div);
    chatLog.scrollTop = chatLog.scrollHeight;
    return div;
  }

  /* ---------- Conexiones ---------- */

  var connectionList = document.getElementById("connectionList");
  var imageKeyNote = document.getElementById("imageKeyNote");

  function renderConnections() {
    if (!connectionList) return;
    var rows = [
      ["Cerebro (Gemini)", serverStatus.gemini ? "conectado" : "modo local"],
      ["Imágenes", serverStatus.images ? "listas" : "falta la clave de Gemini"],
      ["Búsqueda en internet", serverStatus.web_search ? "lista" : "no disponible"],
      ["Voz del servidor", serverStatus.tts ? "lista" : "navegador"],
      ["Reconocimiento de voz", serverStatus.stt ? "servidor" : "navegador"]
    ];
    connectionList.innerHTML = "";
    rows.forEach(function (row) {
      var li = document.createElement("li");
      var name = document.createElement("span");
      name.textContent = row[0];
      var state = document.createElement("span");
      state.className = "conn-state";
      state.textContent = row[1];
      li.appendChild(name);
      li.appendChild(state);
      connectionList.appendChild(li);
    });
    if (imageKeyNote) imageKeyNote.hidden = !!serverStatus.images;
  }

  /* ---------- Google (Gmail + Calendario) ---------- */

  var googleStatus = document.getElementById("googleStatus");
  var googleConnectBtn = document.getElementById("googleConnectBtn");
  var googleData = document.getElementById("googleData");
  var gmailList = document.getElementById("gmailList");
  var calendarList = document.getElementById("calendarList");

  function renderMiniList(ul, items, emptyText) {
    if (!ul) return;
    ul.innerHTML = "";
    if (!items || !items.length) {
      var li = document.createElement("li");
      li.textContent = emptyText;
      ul.appendChild(li);
      return;
    }
    items.forEach(function (item) {
      var li = document.createElement("li");
      li.textContent = item;
      ul.appendChild(li);
    });
  }

  function loadGoogle() {
    if (!googleStatus) return;
    fetch("/api/google/status")
      .then(function (res) { return res.json(); })
      .then(function (data) {
        if (data && data.connected) {
          googleStatus.textContent = "Google: conectado" + (data.email ? " (" + data.email + ")" : "");
          if (googleConnectBtn) googleConnectBtn.hidden = true;
          if (googleData) googleData.hidden = false;
          fetch("/api/gmail").then(function (r) { return r.json(); }).then(function (g) {
            renderMiniList(gmailList, (g.emails || []).map(function (e) { return e.subject + " — " + e.from; }), "Sin correos recientes.");
          }).catch(function () { renderMiniList(gmailList, [], "No se pudo leer el correo."); });
          fetch("/api/calendar").then(function (r) { return r.json(); }).then(function (c) {
            renderMiniList(calendarList, (c.events || []).map(function (e) { return e.summary + " — " + e.start; }), "Sin eventos próximos.");
          }).catch(function () { renderMiniList(calendarList, [], "No se pudo leer el calendario."); });
        } else {
          googleStatus.textContent = "Google: sin conectar. Conéctalo para que Jarvis lea tu correo y tu calendario.";
          if (googleConnectBtn) googleConnectBtn.hidden = false;
          if (googleData) googleData.hidden = true;
        }
      })
      .catch(function () {
        googleStatus.textContent = "Google: no se pudo comprobar la conexión.";
      });
  }

  /* ---------- Imágenes ---------- */

  var imageForm = document.getElementById("imageForm");
  var imageInput = document.getElementById("imageInput");
  var imageStatus = document.getElementById("imageStatus");
  var imageResult = document.getElementById("imageResult");
  var imageHistory = document.getElementById("imageHistory");

  function addToHistory(dataUri, prompt) {
    if (!imageHistory) return;
    var img = document.createElement("img");
    img.src = dataUri;
    img.alt = prompt;
    img.title = prompt;
    img.className = "history-thumb";
    img.addEventListener("click", function () {
      if (!imageResult) return;
      imageResult.innerHTML = "";
      var big = document.createElement("img");
      big.src = dataUri;
      big.alt = prompt;
      imageResult.appendChild(big);
    });
    imageHistory.insertBefore(img, imageHistory.firstChild);
    while (imageHistory.children.length > 6) {
      imageHistory.removeChild(imageHistory.lastChild);
    }
  }

  if (imageForm) {
    imageForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var prompt = (imageInput.value || "").trim();
      if (!prompt) return;
      imageStatus.textContent = "Generando imagen…";
      if (imageResult) imageResult.innerHTML = "";
      fetch("/api/image", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: prompt })
      })
        .then(function (res) { return res.json().then(function (data) { return { ok: res.ok, data: data }; }); })
        .then(function (wrapped) {
          if (wrapped.ok && wrapped.data && wrapped.data.image) {
            imageStatus.textContent = "";
            var img = document.createElement("img");
            img.src = wrapped.data.image;
            img.alt = prompt;
            imageResult.appendChild(img);
            addToHistory(wrapped.data.image, prompt);
            imageInput.value = "";
          } else {
            var msg = (wrapped.data && wrapped.data.error) ? wrapped.data.error : "No se pudo generar la imagen.";
            imageStatus.textContent = msg;
            if (wrapped.data && wrapped.data.needs_key && imageKeyNote) imageKeyNote.hidden = false;
          }
        })
        .catch(function () {
          imageStatus.textContent = "No pude contactar al servidor. Revisa que esté corriendo e inténtalo de nuevo.";
        });
    });
  }

  /* ---------- Skills ---------- */

  var skillList = document.getElementById("skillList");
  var skillSearch = document.getElementById("skillSearch");
  var skillCount = document.getElementById("skillCount");
  var skillActive = document.getElementById("skillActive");
  var skillActiveName = document.getElementById("skillActiveName");
  var skillClear = document.getElementById("skillClear");
  var skillDetail = document.getElementById("skillDetail");
  var allSkills = [];
  var selectedSkill = null;

  function renderSkillList(filter) {
    if (!skillList) return;
    var q = (filter || "").trim().toLowerCase();
    skillList.innerHTML = "";
    var shown = 0;
    allSkills.forEach(function (skill) {
      var hay = (skill.name + " " + (skill.description || "")).toLowerCase();
      if (q && hay.indexOf(q) === -1) return;
      if (shown >= 60) return;
      shown++;
      var li = document.createElement("li");
      li.className = "skill-item" + (selectedSkill === skill.name ? " is-active" : "");
      var name = document.createElement("button");
      name.type = "button";
      name.className = "skill-name";
      name.textContent = skill.name;
      name.addEventListener("click", function () {
        selectedSkill = skill.name;
        skillActiveName.textContent = skill.name;
        skillActive.hidden = false;
        renderSkillList(skillSearch ? skillSearch.value : "");
      });
      var desc = document.createElement("span");
      desc.className = "skill-desc";
      desc.textContent = skill.description || "";
      var view = document.createElement("button");
      view.type = "button";
      view.className = "skill-view";
      view.textContent = "Ver";
      view.addEventListener("click", function () {
        fetch("/api/skills/" + encodeURIComponent(skill.name))
          .then(function (res) { return res.json(); })
          .then(function (data) {
            skillDetail.hidden = false;
            skillDetail.textContent = (data && data.content) ? data.content : "No se pudo cargar la skill.";
          })
          .catch(function () {
            skillDetail.hidden = false;
            skillDetail.textContent = "No se pudo cargar la skill.";
          });
      });
      li.appendChild(name);
      li.appendChild(desc);
      li.appendChild(view);
      skillList.appendChild(li);
    });
    if (skillCount) skillCount.textContent = allSkills.length + " skills cargadas.";
  }

  function loadSkills() {
    fetch("/api/skills")
      .then(function (res) { return res.json(); })
      .then(function (data) {
        allSkills = (data && Array.isArray(data.skills)) ? data.skills : [];
        renderSkillList("");
      })
      .catch(function () {
        if (skillCount) skillCount.textContent = "No se pudieron cargar las skills.";
      });
  }

  if (skillSearch) {
    skillSearch.addEventListener("input", function () { renderSkillList(skillSearch.value); });
  }
  if (skillClear) {
    skillClear.addEventListener("click", function () {
      selectedSkill = null;
      skillActive.hidden = true;
      renderSkillList(skillSearch ? skillSearch.value : "");
    });
  }

  /* ---------- Estado del servidor y agentes ---------- */

  function renderStatus() {
    var parts = [];
    if (serverStatus.tts) {
      parts.push("Voz del servidor: lista");
    } else {
      parts.push("Voz del servidor: no instalada, uso la del navegador");
    }
    if (serverStatus.stt) {
      parts.push("Reconocimiento de voz: servidor");
    } else {
      parts.push("Reconocimiento de voz: navegador");
    }
    if (serverStatus.gemini) {
      parts.push("Gemini: conectado");
    } else {
      parts.push("Gemini: modo local");
    }
    if (serverStatus.web_search) {
      parts.push("Búsqueda en internet: lista");
    }
    statusLine.textContent = parts.join(" · ");
    statusLine.classList.toggle("ok", serverStatus.tts && serverStatus.stt);
    statusLine.classList.toggle("warn", !(serverStatus.tts && serverStatus.stt));
  }

  function loadStatus() {
    return fetch("/api/status")
      .then(function (res) { return res.json(); })
      .then(function (data) {
        serverStatus.tts = !!data.tts;
        serverStatus.stt = !!data.stt;
        serverStatus.gemini = !!data.gemini;
        serverStatus.web_search = !!data.web_search;
        serverStatus.images = !!data.images;
        if (data.version) serverStatus.version = data.version;
        renderStatus();
        renderConnections();
      })
      .catch(function () {
        serverStatus.tts = false;
        serverStatus.stt = false;
        serverStatus.gemini = false;
        statusLine.textContent = "No se pudo contactar al servidor, uso la voz del navegador";
        statusLine.classList.add("warn");
        renderConnections();
      });
  }

  function renderAgentChips(agents) {
    agentChips.innerHTML = "";
    var all = document.createElement("button");
    all.type = "button";
    all.className = "chip chip-all" + (selectedAgent === null ? " is-active" : "");
    all.dataset.agent = "";
    all.textContent = "General";
    agentChips.appendChild(all);
    agents.forEach(function (agent) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip" + (selectedAgent === agent.id ? " is-active" : "");
      chip.dataset.agent = agent.id;
      chip.textContent = agent.name || agent.id;
      agentChips.appendChild(chip);
    });
  }

  function loadAgents() {
    return fetch("/api/agents")
      .then(function (res) { return res.json(); })
      .then(function (data) {
        var agents = (data && Array.isArray(data.agents) && data.agents.length)
          ? data.agents
          : FALLBACK_AGENTS;
        renderAgentChips(agents);
      })
      .catch(function () {
        renderAgentChips(FALLBACK_AGENTS);
      });
  }

  agentChips.addEventListener("click", function (event) {
    var chip = event.target.closest(".chip");
    if (!chip) return;
    selectedAgent = chip.dataset.agent ? chip.dataset.agent : null;
    var chips = agentChips.querySelectorAll(".chip");
    chips.forEach(function (c) { c.classList.toggle("is-active", c === chip); });
  });

  /* ---------- Chat ---------- */

  function sendChat(text) {
    var clean = (text || "").trim();
    if (!clean) return;
    addMessage("user", clean, "Tú");
    isThinking = true;
    setOrbFromState();

    fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: clean, agent: selectedAgent, skill: selectedSkill })
    })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        isThinking = false;
        setOrbFromState();
        var reply = (data && data.reply) ? data.reply : "No recibí respuesta del servidor.";
        var agentName = (data && data.agent) ? data.agent : "Jarvis";
        var source = (data && data.source) ? " · " + data.source : "";
        var skills = (data && data.skills && data.skills.length) ? " · skill: " + data.skills.join(", ") : "";
        addMessage("jarvis", reply, "Jarvis — " + agentName + source + skills);
        if (voiceEnabled) hablar(reply);
      })
      .catch(function () {
        isThinking = false;
        setOrbFromState();
        addMessage("error", "No pude contactar al servidor. Revisa que esté corriendo en el puerto 8765 e inténtalo de nuevo.", "Error");
      });
  }

  chatForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var text = chatInput.value;
    chatInput.value = "";
    sendChat(text);
    chatInput.focus();
  });

  /* ---------- Hablar: TTS (servidor primero, navegador si falla) ---------- */

  function stopSpeaking() {
    if (currentAudio) {
      currentAudio.pause();
      currentAudio = null;
    }
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    isSpeaking = false;
    setOrbFromState();
  }

  function hablarConNavegador(texto) {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    var utterance = new SpeechSynthesisUtterance(texto);
    utterance.lang = "es-MX";
    var voices = window.speechSynthesis.getVoices();
    var esVoice = null;
    for (var i = 0; i < voices.length; i++) {
      if (voices[i].lang && voices[i].lang.toLowerCase().indexOf("es-mx") === 0) { esVoice = voices[i]; break; }
    }
    if (!esVoice) {
      for (var j = 0; j < voices.length; j++) {
        if (voices[j].lang && voices[j].lang.toLowerCase().indexOf("es") === 0) { esVoice = voices[j]; break; }
      }
    }
    if (esVoice) utterance.voice = esVoice;
    utterance.onstart = function () { isSpeaking = true; setOrbFromState(); };
    utterance.onend = function () { isSpeaking = false; setOrbFromState(); };
    utterance.onerror = function () { isSpeaking = false; setOrbFromState(); };
    window.speechSynthesis.speak(utterance);
  }

  function hablar(texto) {
    if (!voiceEnabled || !texto) return;
    stopSpeaking();
    fetch("/api/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: texto, voice: VOICE_NAME })
    })
      .then(function (res) {
        if (!res.ok) throw new Error("TTS no disponible: " + res.status);
        return res.blob();
      })
      .then(function (blob) {
        var url = URL.createObjectURL(blob);
        var audio = new Audio(url);
        currentAudio = audio;
        audio.onplay = function () { isSpeaking = true; setOrbFromState(); };
        audio.onended = function () {
          URL.revokeObjectURL(url);
          if (currentAudio === audio) currentAudio = null;
          isSpeaking = false;
          setOrbFromState();
        };
        audio.onerror = function () {
          URL.revokeObjectURL(url);
          if (currentAudio === audio) currentAudio = null;
          isSpeaking = false;
          setOrbFromState();
          hablarConNavegador(texto);
        };
        audio.play().catch(function () {
          isSpeaking = false;
          setOrbFromState();
          hablarConNavegador(texto);
        });
      })
      .catch(function () {
        // 503 u otro error del servidor: alternativa del navegador.
        hablarConNavegador(texto);
      });
  }

  voiceToggle.addEventListener("change", function () {
    voiceEnabled = voiceToggle.checked;
    if (!voiceEnabled) stopSpeaking();
  });

  /* ---------- Micrófono, energía y ondas ---------- */

  function ensureAudioContext(stream) {
    if (!audioCtx) {
      var AudioContextClass = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextClass) return false;
      audioCtx = new AudioContextClass();
    }
    if (audioCtx.state === "suspended") audioCtx.resume();
    if (!micSource) {
      micSource = audioCtx.createMediaStreamSource(stream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 2048;
      micSource.connect(analyser);
    }
    return true;
  }

  function getMicrophone() {
    if (micStream) return Promise.resolve(micStream);
    return navigator.mediaDevices.getUserMedia({ audio: true })
      .then(function (stream) {
        micStream = stream;
        ensureAudioContext(stream);
        return stream;
      });
  }

  function measureEnergy() {
    if (!analyser) return 0;
    var data = new Uint8Array(analyser.fftSize);
    analyser.getByteTimeDomainData(data);
    var sum = 0;
    for (var i = 0; i < data.length; i++) {
      var v = (data[i] - 128) / 128;
      sum += v * v;
    }
    return Math.sqrt(sum / data.length);
  }

  function drawWave() {
    waveTime += 0.06;
    var w = waveCanvas.width;
    var h = waveCanvas.height;
    waveCtx.clearRect(0, 0, w, h);
    waveCtx.lineWidth = 2;
    waveCtx.strokeStyle = "#00d4ff";
    waveCtx.shadowColor = "rgba(0, 212, 255, 0.7)";
    waveCtx.shadowBlur = 8;
    waveCtx.beginPath();

    if (analyser && (manualRecording || vadRecording || alwaysListening)) {
      // Onda real del micrófono.
      var data = new Uint8Array(analyser.fftSize);
      analyser.getByteTimeDomainData(data);
      var step = Math.floor(data.length / w);
      for (var x = 0; x < w; x++) {
        var v = data[x * step] / 128 - 1;
        var y = h / 2 + v * (h / 2 - 6);
        if (x === 0) waveCtx.moveTo(x, y); else waveCtx.lineTo(x, y);
      }
    } else if (isSpeaking) {
      // Onda animada mientras Jarvis habla.
      for (var sx = 0; sx < w; sx++) {
        var amp = Math.sin(sx * 0.02 + waveTime * 2) * 0.55 + Math.sin(sx * 0.045 - waveTime * 3.1) * 0.45;
        var sy = h / 2 + amp * (h / 2 - 10) * (0.55 + 0.45 * Math.sin(waveTime));
        if (sx === 0) waveCtx.moveTo(sx, sy); else waveCtx.lineTo(sx, sy);
      }
    } else {
      // Reposo: línea suave casi plana.
      for (var ix = 0; ix < w; ix++) {
        var iy = h / 2 + Math.sin(ix * 0.02 + waveTime) * 3;
        if (ix === 0) waveCtx.moveTo(ix, iy); else waveCtx.lineTo(ix, iy);
      }
    }
    waveCtx.stroke();
    waveCtx.shadowBlur = 0;

    // Medidor de energía y VAD.
    lastEnergy = measureEnergy();
    var pct = Math.min(100, Math.round(lastEnergy * 220));
    energyMeter.style.width = pct + "%";
    energyValue.textContent = pct + "%";
    if (alwaysListening && !manualRecording && !isSpeaking) runVad(lastEnergy);
    requestAnimationFrame(drawWave);
  }

  /* ---------- Detección por energía (VAD simple) ---------- */

  function runVad(energy) {
    var now = Date.now();
    if (!vadRecording) {
      if (energy > VAD_THRESHOLD) {
        if (vadAboveSince === null) vadAboveSince = now;
        if (now - vadAboveSince >= VAD_START_MS) {
          vadAboveSince = null;
          vadBelowSince = null;
          startRecording(true);
        }
      } else {
        vadAboveSince = null;
      }
    } else {
      if (energy <= VAD_THRESHOLD) {
        if (vadBelowSince === null) vadBelowSince = now;
        if (now - vadBelowSince >= VAD_STOP_MS) {
          vadBelowSince = null;
          stopRecording(true);
        }
      } else {
        vadBelowSince = null;
      }
    }
  }

  /* ---------- Escuchar: STT (servidor primero, navegador si falla) ---------- */

  function recognizeWithBrowser() {
    var Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) {
      addMessage("error", "Este navegador no tiene reconocimiento de voz. Escribe tu mensaje en el campo de texto.", "Error");
      return;
    }
    var recognition = new Recognition();
    recognition.lang = "es-MX";
    recognition.interimResults = false;
    recognition.maxAlternatives = 1;
    setOrb("listening", "Escuchando (navegador)");
    recognition.onresult = function (event) {
      var text = event.results[0][0].transcript;
      setOrbFromState();
      if (text) sendChat(text);
    };
    recognition.onerror = function () {
      setOrbFromState();
      addMessage("error", "No pude entender tu voz. Inténtalo de nuevo o escribe tu mensaje.", "Error");
    };
    recognition.onend = function () { setOrbFromState(); };
    try { recognition.start(); } catch (e) { setOrbFromState(); }
  }

  function sendAudioToStt(blob) {
    isThinking = true;
    setOrbFromState();
    fetch("/api/stt", {
      method: "POST",
      headers: { "Content-Type": "audio/webm" },
      body: blob
    })
      .then(function (res) {
        if (!res.ok) throw new Error("STT no disponible: " + res.status);
        return res.json();
      })
      .then(function (data) {
        isThinking = false;
        setOrbFromState();
        var text = (data && data.text) ? data.text.trim() : "";
        if (text) {
          sendChat(text);
        } else {
          addMessage("error", "No se reconoció nada en el audio. Inténtalo de nuevo.", "Error");
        }
      })
      .catch(function () {
        // 503 u otro error: el servidor no tiene STT.
        isThinking = false;
        serverStatus.stt = false;
        renderStatus();
        setOrbFromState();
        addMessage("jarvis", "El servidor no tiene reconocimiento de voz. Habla de nuevo usando el micrófono del navegador.", "Jarvis");
        recognizeWithBrowser();
      });
  }

  function startRecording(isVad) {
    if (manualRecording || vadRecording) return;
    // Si el servidor no tiene STT, usa directamente el navegador.
    if (!serverStatus.stt) {
      recognizeWithBrowser();
      return;
    }
    getMicrophone()
      .then(function (stream) {
        recordedChunks = [];
        var mime = "";
        if (window.MediaRecorder && MediaRecorder.isTypeSupported("audio/webm")) mime = "audio/webm";
        mediaRecorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
        mediaRecorder.ondataavailable = function (event) {
          if (event.data && event.data.size > 0) recordedChunks.push(event.data);
        };
        mediaRecorder.onstop = function () {
          var blob = new Blob(recordedChunks, { type: "audio/webm" });
          recordedChunks = [];
          if (blob.size > 0) sendAudioToStt(blob);
        };
        mediaRecorder.start();
        if (isVad) vadRecording = true; else manualRecording = true;
        talkBtn.classList.add("is-recording");
        talkBtn.textContent = "Grabando… suelta para enviar";
        setOrbFromState();
      })
      .catch(function () {
        addMessage("error", "No pude acceder al micrófono. Revisa el permiso del navegador.", "Error");
      });
  }

  function stopRecording(isVad) {
    if (isVad && !vadRecording) return;
    if (!isVad && !manualRecording) return;
    if (mediaRecorder && mediaRecorder.state !== "inactive") mediaRecorder.stop();
    if (isVad) vadRecording = false; else manualRecording = false;
    talkBtn.classList.remove("is-recording");
    talkBtn.textContent = "Hablar";
    setOrbFromState();
  }

  // Botón "Hablar": pulsar para hablar, soltar para enviar.
  talkBtn.addEventListener("pointerdown", function (event) {
    event.preventDefault();
    stopSpeaking();
    startRecording(false);
  });
  talkBtn.addEventListener("pointerup", function () { stopRecording(false); });
  talkBtn.addEventListener("pointerleave", function () { stopRecording(false); });
  talkBtn.addEventListener("pointercancel", function () { stopRecording(false); });
  // Respaldo por teclado: Enter o Espacio en el botón también graba.
  talkBtn.addEventListener("keydown", function (event) {
    if ((event.key === " " || event.key === "Enter") && !manualRecording) {
      event.preventDefault();
      startRecording(false);
    }
  });
  talkBtn.addEventListener("keyup", function (event) {
    if (event.key === " " || event.key === "Enter") stopRecording(false);
  });

  /* ---------- Escuchar siempre ---------- */

  alwaysListenToggle.addEventListener("change", function () {
    alwaysListening = alwaysListenToggle.checked;
    vadAboveSince = null;
    vadBelowSince = null;
    if (alwaysListening) {
      getMicrophone().catch(function () {
        alwaysListening = false;
        alwaysListenToggle.checked = false;
        addMessage("error", "No pude acceder al micrófono para la escucha continua. Revisa el permiso del navegador.", "Error");
      });
    } else if (vadRecording) {
      stopRecording(true);
    }
    setOrbFromState();
  });

  /* ---------- Inicio ---------- */

  loadStatus();
  loadAgents();
  loadSkills();
  loadGoogle();
  setOrbFromState();
  requestAnimationFrame(drawWave);
})();
