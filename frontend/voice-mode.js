"use strict";
/* Pandora Astra — Modo de voz + Câmera (frente separada, sem tocar app.js).
   Injeta por MutationObserver no composer da conversa logada (#chat-input):
   - botão Câmera: preview getUserMedia com tirar foto; sem permissão/suporte,
     fallback honesto para input accept="image/*" capture="environment".
     A foto entra pelo fluxo de anexo existente (#attach-input → uploadAttachment).
   - botão Modo de voz: overlay com orbe animado; MediaRecorder →
     POST /api/v1/media/transcribe (Whisper local, cota do plano) → texto
     enviado pelo fluxo existente (#chat-input + #chat-send) → aguarda a
     resposta nova no DOM → POST /api/v1/media/tts e toca o áudio.
   Microfone/câmera só ligam com permissão do navegador e desligam ao fechar.
   Visitante/home ficam fora: sem conversa não há anexo nem resposta p/ ouvir. */
(function () {
  var API = "/api/v1";
  var MAX_RECORD_MS = 120000;      // teto de gravação por turno (2 min)
  var TTS_MAX_CHARS = 2000;        // teto real da rota /media/tts
  var RESPONSE_TIMEOUT_MS = 180000;

  function $(sel, root) { return (root || document).querySelector(sel); }
  function toast(msg) {
    if (typeof window.toast === "function") { window.toast(msg); return; }
    var el = $("#toast");
    if (!el) return;
    el.textContent = msg; el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.hidden = true; }, 4200);
  }
  function errMessage(data, status) {
    if (data && data.error && data.error.message) return data.error.message;
    if (data && typeof data.detail === "string") return data.detail;
    return "Erro HTTP " + status;
  }
  function isSecure() {
    return window.isSecureContext ||
      /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
  }
  function mediaDevices() {
    return (navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function")
      ? navigator.mediaDevices : null;
  }
  function permissionText(kind, err) {
    var name = err && err.name;
    if (name === "NotAllowedError" || name === "SecurityError") {
      return kind === "camera"
        ? "Câmera bloqueada: permita o acesso à câmera nas configurações do navegador, ou envie uma foto do aparelho."
        : "Microfone bloqueado: permita o acesso ao microfone nas configurações do navegador para usar o modo de voz.";
    }
    if (name === "NotFoundError" || name === "OverconstrainedError") {
      return kind === "camera"
        ? "Nenhuma câmera encontrada neste aparelho. Envie uma foto do aparelho."
        : "Nenhum microfone encontrado neste aparelho.";
    }
    if (name === "NotReadableError") {
      return (kind === "camera" ? "A câmera" : "O microfone") +
        " está em uso por outro aplicativo. Feche-o e tente de novo.";
    }
    return "Não foi possível acessar " +
      (kind === "camera" ? "a câmera" : "o microfone") +
      (err && err.message ? " (" + err.message + ")" : "") + ".";
  }

  /* ================= Injeção no composer ================= */
  var captureInput = null; // input capture=environment (fallback upload)

  function ensureCaptureInput(bar) {
    if (captureInput && captureInput.isConnected) return captureInput;
    captureInput = document.createElement("input");
    captureInput.type = "file";
    captureInput.accept = "image/*";
    captureInput.setAttribute("capture", "environment");
    captureInput.hidden = true;
    captureInput.setAttribute("aria-hidden", "true");
    captureInput.tabIndex = -1;
    captureInput.addEventListener("change", function () {
      var file = captureInput.files && captureInput.files[0];
      captureInput.value = "";
      if (file) attachPhoto(file);
    });
    bar.appendChild(captureInput);
    return captureInput;
  }

  function inject() {
    var input = $("#chat-input");
    if (!input) return;
    var bar = input.closest(".chat-composer") &&
      $(".composer-bar", input.closest(".chat-composer"));
    if (!bar || bar.querySelector("[data-vm-injected]")) return;

    /* Anexo já existe: garantir visível, nunca duplicar. */
    var attach = $("#attach-input", bar) || $("#attach-input");
    if (attach) {
      var label = attach.closest("label");
      if (label) {
        label.hidden = false;
        if (label.style.display === "none") label.style.display = "";
      }
    }

    var camBtn = document.createElement("button");
    camBtn.type = "button";
    camBtn.className = "btn btn-sm vm-composer-btn";
    camBtn.dataset.vmInjected = "camera";
    camBtn.innerHTML = '<span aria-hidden="true">📷</span> Câmera';
    camBtn.title = "Tirar foto com a câmera e anexar à conversa";
    camBtn.setAttribute("aria-label", "Câmera: tirar foto e anexar à conversa");
    camBtn.addEventListener("click", function () { openCamera(camBtn); });

    var voiceBtn = document.createElement("button");
    voiceBtn.type = "button";
    voiceBtn.className = "btn btn-sm vm-composer-btn vm-voice-btn";
    voiceBtn.dataset.vmInjected = "voice";
    voiceBtn.innerHTML =
      '<span class="vm-orb-dot" aria-hidden="true"></span> Modo de voz';
    voiceBtn.title = "Conversar por voz com a Pandora Astra";
    voiceBtn.setAttribute("aria-label", "Abrir o modo de voz");
    voiceBtn.addEventListener("click", function () { openVoice(voiceBtn); });

    /* Posição: logo após o Ditar (ou após o Anexar), mesmo estilo dos demais. */
    var anchor = $("#chat-dictate", bar) ||
      (attach && attach.closest("label"));
    if (anchor && anchor.parentNode === bar) {
      anchor.after(camBtn); camBtn.after(voiceBtn);
    } else {
      var spacer = $(".spacer", bar);
      if (spacer) { bar.insertBefore(camBtn, spacer); bar.insertBefore(voiceBtn, spacer); }
      else { bar.appendChild(camBtn); bar.appendChild(voiceBtn); }
    }
    ensureCaptureInput(bar);
  }

  var injectQueued = false;
  function queueInject() {
    if (injectQueued) return;
    injectQueued = true;
    var run = function () {
      if (!injectQueued) return;
      injectQueued = false;
      inject();
      /* Saiu da conversa com overlay aberto: fecha sem deixar mic/câmera ligados. */
      if (!$("#chat-input")) { closeVoice(true); closeCamera(true); }
    };
    /* rAF agrupa re-renders; setTimeout garante em aba de fundo/headless,
       onde rAF pode ficar pausado e os botões nunca apareceriam. */
    requestAnimationFrame(run);
    setTimeout(run, 60);
  }
  new MutationObserver(queueInject)
    .observe(document.body, { childList: true, subtree: true });
  inject();

  /* ================= Foto → anexo existente ================= */
  function conversationIdFromDom() {
    /* Só p/ fallback de upload direto; nunca exibido nem logado. */
    var a = $('#attachments a[href*="/conversations/"]');
    var m = a && a.getAttribute("href").match(/\/conversations\/(\d+)\//);
    if (m) return m[1];
    m = location.pathname.match(/conversations?\/(\d+)/);
    return m ? m[1] : null;
  }

  function attachPhoto(file) {
    var attach = $("#attach-input");
    /* Caminho principal: mesmo change handler do app (uploadAttachment). */
    if (attach && typeof DataTransfer === "function") {
      try {
        var dt = new DataTransfer();
        dt.items.add(file);
        attach.files = dt.files;
        attach.dispatchEvent(new Event("change", { bubbles: true }));
        var input = $("#chat-input");
        if (input) input.focus();
        return;
      } catch (e) { /* cai no upload direto abaixo */ }
    }
    var convId = conversationIdFromDom();
    if (!convId) {
      toast("Não foi possível anexar a foto nesta tela. Use o botão Anexar.");
      return;
    }
    var form = new FormData();
    form.append("file", file);
    fetch(API + "/conversations/" + convId + "/attachments", {
      method: "POST", credentials: "same-origin",
      headers: { "X-Requested-With": "PandoraAstra" }, body: form,
    }).then(function (resp) {
      if (!resp.ok) throw new Error("Erro HTTP " + resp.status);
      toast("Foto anexada à conversa. Escreva sua mensagem e envie.");
    }).catch(function (err) {
      toast("Falha ao anexar a foto: " + err.message);
    });
  }

  /* ================= Câmera ================= */
  var cam = null; // {root, stream, video, invoker, facing}

  function openCamera(invoker) {
    if (cam) return;
    var bar = invoker && invoker.closest(".composer-bar");
    if (!isSecure() || !mediaDevices()) {
      /* Sem getUserMedia (http, navegador antigo): câmera nativa/upload. */
      if (bar) { ensureCaptureInput(bar).click(); return; }
      toast("Câmera não suportada neste navegador. Use o botão Anexar.");
      return;
    }
    var root = document.createElement("div");
    root.className = "vm-backdrop";
    root.innerHTML =
      '<div class="vm-camera-card" role="dialog" aria-modal="true" ' +
      'aria-label="Câmera">' +
      '<div class="vm-camera-head"><strong>📷 Câmera</strong>' +
      '<button type="button" class="vm-icon-btn" data-vm-cam-close ' +
      'aria-label="Fechar câmera">✕</button></div>' +
      '<div class="vm-camera-stage">' +
      '<video class="vm-camera-video" autoplay playsinline muted></video>' +
      '<p class="vm-camera-msg" role="status">Pedindo permissão da câmera…</p>' +
      '</div>' +
      '<p class="vm-privacy">A câmera só liga com a sua permissão e desliga ' +
      'ao fechar. Nada é gravado: a foto só entra na conversa quando você ' +
      'toca em “Tirar foto”.</p>' +
      '<div class="vm-camera-actions">' +
      '<button type="button" class="btn" data-vm-cam-flip>🔄 Virar</button>' +
      '<button type="button" class="btn" data-vm-cam-upload>Enviar do aparelho</button>' +
      '<button type="button" class="btn btn-primary" data-vm-cam-shot disabled>Tirar foto</button>' +
      '</div></div>';
    document.body.appendChild(root);
    cam = { root: root, stream: null, invoker: invoker || null,
            facing: "environment", video: $(".vm-camera-video", root) };
    $("[data-vm-cam-close]", root).addEventListener("click", function () { closeCamera(); });
    root.addEventListener("click", function (e) { if (e.target === root) closeCamera(); });
    $("[data-vm-cam-upload]", root).addEventListener("click", function () {
      var b = cam.invoker && cam.invoker.closest(".composer-bar");
      closeCamera(true);
      if (b) ensureCaptureInput(b).click();
    });
    $("[data-vm-cam-flip]", root).addEventListener("click", function () {
      cam.facing = cam.facing === "environment" ? "user" : "environment";
      startCameraStream();
    });
    $("[data-vm-cam-shot]", root).addEventListener("click", takePhoto);
    document.addEventListener("keydown", camKeydown, true);
    $("[data-vm-cam-close]", root).focus();
    startCameraStream();
  }

  function camKeydown(e) {
    if (cam && e.key === "Escape") { e.preventDefault(); closeCamera(); }
  }

  function stopStream(stream) {
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
  }

  function startCameraStream() {
    if (!cam) return;
    var msg = $(".vm-camera-msg", cam.root);
    var shot = $("[data-vm-cam-shot]", cam.root);
    stopStream(cam.stream); cam.stream = null;
    shot.disabled = true;
    msg.hidden = false;
    msg.textContent = "Pedindo permissão da câmera…";
    mediaDevices().getUserMedia({
      video: { facingMode: { ideal: cam.facing } }, audio: false,
    }).then(function (stream) {
      if (!cam) { stopStream(stream); return; }
      cam.stream = stream;
      cam.video.srcObject = stream;
      msg.hidden = true;
      shot.disabled = false;
    }).catch(function (err) {
      if (!cam) return;
      /* Permissão negada/sem câmera: honesto + fallback visível. */
      msg.hidden = false;
      msg.textContent = permissionText("camera", err);
      var up = $("[data-vm-cam-upload]", cam.root);
      if (up) up.focus();
    });
  }

  function takePhoto() {
    if (!cam || !cam.video.videoWidth) return;
    var video = cam.video;
    var canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d").drawImage(video, 0, 0);
    canvas.toBlob(function (blob) {
      if (!blob) { toast("Não foi possível capturar a foto. Tente de novo."); return; }
      var d = new Date();
      var pad = function (n) { return String(n).padStart(2, "0"); };
      var name = "foto-" + d.getFullYear() + pad(d.getMonth() + 1) +
        pad(d.getDate()) + "-" + pad(d.getHours()) + pad(d.getMinutes()) +
        pad(d.getSeconds()) + ".jpg";
      closeCamera(true);
      attachPhoto(new File([blob], name, { type: "image/jpeg" }));
    }, "image/jpeg", 0.92);
  }

  function closeCamera(silent) {
    if (!cam) return;
    document.removeEventListener("keydown", camKeydown, true);
    stopStream(cam.stream);
    if (cam.video) cam.video.srcObject = null;
    var invoker = cam.invoker;
    cam.root.remove();
    cam = null;
    if (!silent && invoker && invoker.isConnected) invoker.focus();
  }

  /* ================= Modo de voz ================= */
  var voice = null; /* estado do overlay, ver openVoice */

  var STATE_TEXT = {
    idle: "Toque no orbe para falar",
    listening: "Ouvindo… toque para enviar",
    transcribing: "Transcrevendo sua voz…",
    thinking: "Pensando…",
    speaking: "Falando… toque para interromper",
    error: "Algo não deu certo",
  };

  function openVoice(invoker) {
    if (voice) return;
    if (!$("#chat-input")) {
      toast("Abra uma conversa para usar o modo de voz.");
      return;
    }
    var root = document.createElement("div");
    root.className = "vm-overlay";
    root.innerHTML =
      '<div class="vm-panel" role="dialog" aria-modal="true" ' +
      'aria-label="Modo de voz da Pandora Astra">' +
      '<button type="button" class="vm-icon-btn vm-close" data-vm-close ' +
      'aria-label="Fechar modo de voz">✕</button>' +
      '<p class="vm-eyebrow">Pandora Astra · Modo de voz</p>' +
      '<button type="button" class="vm-orb" data-vm-orb ' +
      'aria-label="Falar">' +
      '<span class="vm-orb-ring vm-orb-ring-a" aria-hidden="true"></span>' +
      '<span class="vm-orb-ring vm-orb-ring-b" aria-hidden="true"></span>' +
      '<span class="vm-orb-core" aria-hidden="true"></span>' +
      '<span class="vm-eq" aria-hidden="true">' +
      '<i></i><i></i><i></i><i></i><i></i></span>' +
      '</button>' +
      '<p class="vm-status" data-vm-status role="status" aria-live="polite"></p>' +
      '<p class="vm-timer" data-vm-timer aria-hidden="true"></p>' +
      '<div class="vm-captions">' +
      '<p class="vm-caption vm-caption-user" data-vm-cap-user hidden>' +
      '<span class="vm-caption-who">Você</span><span data-vm-cap-user-text></span></p>' +
      '<p class="vm-caption vm-caption-ai" data-vm-cap-ai hidden>' +
      '<span class="vm-caption-who">Pandora Astra</span>' +
      '<span data-vm-cap-ai-text></span></p>' +
      '</div>' +
      '<p class="vm-error" data-vm-error role="alert" hidden></p>' +
      '<div class="vm-actions">' +
      '<button type="button" class="btn vm-interrupt" data-vm-interrupt hidden>■ Interromper</button>' +
      '<button type="button" class="btn" data-vm-type>⌨ Digitar</button>' +
      '<button type="button" class="btn btn-primary" data-vm-close2>Fechar</button>' +
      '</div>' +
      '<label class="vm-continue"><input type="checkbox" data-vm-continue checked> ' +
      'Continuar ouvindo após a resposta</label>' +
      '<p class="vm-privacy">Microfone e câmera só ligam com a sua permissão. ' +
      'Sua voz é transcrita no servidor (Whisper local) e a resposta é falada ' +
      'pela voz da Pandora — transcrição, mensagem e voz contam na cota do ' +
      'seu plano.</p>' +
      '</div>';
    document.body.appendChild(root);
    voice = {
      root: root, invoker: invoker || null, state: "idle",
      stream: null, recorder: null, chunks: [], startedAt: 0,
      timerId: null, maxTimerId: null, audioCtx: null, analyser: null,
      rafId: null, peak: 0, audio: null, audioUrl: null,
      abort: null, turn: 0, discard: false,
    };
    $("[data-vm-close]", root).addEventListener("click", function () { closeVoice(); });
    $("[data-vm-close2]", root).addEventListener("click", function () { closeVoice(); });
    $("[data-vm-type]", root).addEventListener("click", function () {
      closeVoice(true);
      var input = $("#chat-input");
      if (input) input.focus();
    });
    $("[data-vm-orb]", root).addEventListener("click", orbPressed);
    $("[data-vm-interrupt]", root).addEventListener("click", interrupt);
    document.addEventListener("keydown", voiceKeydown, true);
    setState("idle");
    if (!isSecure() || !mediaDevices() ||
        typeof window.MediaRecorder !== "function") {
      showError(!isSecure()
        ? "O modo de voz precisa de uma conexão segura (HTTPS) para acessar o microfone."
        : "Este navegador não suporta gravação de voz (MediaRecorder). Use o botão Ditar ou o teclado.");
    }
    $("[data-vm-orb]", root).focus();
  }

  function voiceKeydown(e) {
    if (!voice) return;
    if (e.key === "Escape") { e.preventDefault(); closeVoice(); return; }
    if (e.key === "Tab") { /* foco preso no overlay */
      var focusables = voice.root.querySelectorAll(
        "button:not([hidden]), input:not([hidden])");
      if (!focusables.length) return;
      var first = focusables[0], last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault(); last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault(); first.focus();
      }
    }
  }

  function setState(state, statusText) {
    if (!voice) return;
    voice.state = state;
    voice.root.dataset.vmState = state;
    var status = $("[data-vm-status]", voice.root);
    status.textContent = statusText || STATE_TEXT[state] || "";
    var orb = $("[data-vm-orb]", voice.root);
    orb.setAttribute("aria-label", {
      idle: "Falar", listening: "Parar de gravar e enviar",
      transcribing: "Transcrevendo", thinking: "Interromper a resposta",
      speaking: "Interromper a voz", error: "Tentar de novo",
    }[state] || "Modo de voz");
    var interruptBtn = $("[data-vm-interrupt]", voice.root);
    interruptBtn.hidden = !(state === "listening" ||
      state === "transcribing" || state === "thinking" ||
      state === "speaking");
    interruptBtn.textContent = state === "listening"
      ? "✕ Descartar gravação" : "■ Interromper";
    if (state !== "listening") $("[data-vm-timer]", voice.root).textContent = "";
    if (state !== "error") $("[data-vm-error]", voice.root).hidden = true;
  }

  function showError(message) {
    if (!voice) return;
    var el = $("[data-vm-error]", voice.root);
    el.textContent = message;
    el.hidden = false;
    setState("error", "Toque no orbe para tentar de novo");
    el.hidden = false; /* setState(error) não esconde, mas garante */
  }

  function setCaption(who, text) {
    if (!voice) return;
    var box = $("[data-vm-cap-" + who + "]", voice.root);
    $("[data-vm-cap-" + who + "-text]", voice.root).textContent = text;
    box.hidden = !text;
    box.scrollTop = box.scrollHeight;
  }

  function orbPressed() {
    if (!voice) return;
    if (voice.state === "idle" || voice.state === "error") startListening();
    else if (voice.state === "listening") stopListening(false);
    else if (voice.state === "speaking" || voice.state === "thinking" ||
             voice.state === "transcribing") interrupt();
  }

  /* ----- gravação ----- */
  function pickMime() {
    var candidates = ["audio/webm;codecs=opus", "audio/webm",
      "audio/ogg;codecs=opus", "audio/mp4", "audio/wav", ""];
    for (var i = 0; i < candidates.length; i++) {
      if (!candidates[i] ||
          (window.MediaRecorder.isTypeSupported &&
           MediaRecorder.isTypeSupported(candidates[i]))) {
        return candidates[i];
      }
    }
    return "";
  }
  function extFor(mime) {
    if (/mp4|m4a/.test(mime)) return "m4a";
    if (/ogg/.test(mime)) return "ogg";
    if (/wav/.test(mime)) return "wav";
    if (/mpeg|mp3/.test(mime)) return "mp3";
    return "webm"; /* formato aceito pela rota de transcrição */
  }

  function startListening() {
    if (!voice || voice.state === "listening") return;
    if (!isSecure() || !mediaDevices() ||
        typeof window.MediaRecorder !== "function") {
      showError("Gravação de voz indisponível neste navegador/conexão. " +
        "Use o botão Ditar ou o teclado.");
      return;
    }
    var send = $("#chat-send");
    if (send && send.disabled) {
      showError("A Pandora ainda está respondendo a mensagem anterior. " +
        "Aguarde ou interrompa na conversa.");
      return;
    }
    voice.turn += 1;
    var turn = voice.turn;
    setState("idle", "Pedindo permissão do microfone…");
    mediaDevices().getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
      video: false,
    }).then(function (stream) {
      if (!voice || voice.turn !== turn) { stopStream(stream); return; }
      voice.stream = stream;
      voice.chunks = [];
      voice.peak = 0;
      voice.discard = false;
      var mime = pickMime();
      try {
        voice.recorder = mime
          ? new MediaRecorder(stream, { mimeType: mime })
          : new MediaRecorder(stream);
      } catch (e) {
        stopMic();
        showError("Não foi possível iniciar a gravação neste navegador.");
        return;
      }
      voice.recorder.addEventListener("dataavailable", function (e) {
        if (e.data && e.data.size) voice.chunks.push(e.data);
      });
      voice.recorder.addEventListener("stop", function () {
        onRecordingStopped(turn);
      });
      voice.recorder.start(250);
      voice.startedAt = Date.now();
      setState("listening");
      startLevelMeter(stream);
      voice.timerId = setInterval(updateTimer, 250);
      updateTimer();
      voice.maxTimerId = setTimeout(function () {
        if (voice && voice.state === "listening") {
          toast("Limite de 2 minutos de gravação atingido — enviando o que foi falado.");
          stopListening(false);
        }
      }, MAX_RECORD_MS);
    }).catch(function (err) {
      if (!voice || voice.turn !== turn) return;
      showError(permissionText("mic", err));
    });
  }

  function updateTimer() {
    if (!voice || voice.state !== "listening") return;
    var s = Math.floor((Date.now() - voice.startedAt) / 1000);
    $("[data-vm-timer]", voice.root).textContent =
      Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") +
      " · gravando";
  }

  function startLevelMeter(stream) {
    try {
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      voice.audioCtx = new AC();
      var source = voice.audioCtx.createMediaStreamSource(stream);
      voice.analyser = voice.audioCtx.createAnalyser();
      voice.analyser.fftSize = 512;
      source.connect(voice.analyser);
      var data = new Uint8Array(voice.analyser.fftSize);
      var reduced = window.matchMedia &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      var tick = function () {
        if (!voice || voice.state !== "listening" || !voice.analyser) return;
        voice.analyser.getByteTimeDomainData(data);
        var sum = 0;
        for (var i = 0; i < data.length; i++) {
          var v = (data[i] - 128) / 128;
          sum += v * v;
        }
        var rms = Math.sqrt(sum / data.length);
        if (rms > voice.peak) voice.peak = rms;
        if (!reduced) {
          voice.root.style.setProperty("--vm-level",
            Math.min(1, rms * 6).toFixed(3));
        }
        voice.rafId = requestAnimationFrame(tick);
      };
      tick();
    } catch (e) { /* medidor é enfeite: gravação segue sem ele */ }
  }

  function stopMic() {
    if (!voice) return;
    clearInterval(voice.timerId); voice.timerId = null;
    clearTimeout(voice.maxTimerId); voice.maxTimerId = null;
    if (voice.rafId) cancelAnimationFrame(voice.rafId);
    voice.rafId = null;
    if (voice.audioCtx) {
      voice.audioCtx.close().catch(function () {});
      voice.audioCtx = null; voice.analyser = null;
    }
    stopStream(voice.stream);
    voice.stream = null;
    voice.root.style.setProperty("--vm-level", "0");
  }

  function stopListening(discard) {
    if (!voice) return;
    voice.discard = !!discard;
    if (voice.recorder && voice.recorder.state !== "inactive") {
      voice.recorder.stop(); /* onRecordingStopped continua o fluxo */
    } else {
      stopMic();
      setState("idle");
    }
  }

  function onRecordingStopped(turn) {
    if (!voice) return;
    var mime = (voice.recorder && voice.recorder.mimeType) || "audio/webm";
    var blob = new Blob(voice.chunks, { type: mime });
    var seconds = (Date.now() - voice.startedAt) / 1000;
    var peak = voice.peak;
    var discard = voice.discard;
    voice.recorder = null;
    voice.chunks = [];
    stopMic();
    if (discard || voice.turn !== turn) { setState("idle"); return; }
    if (seconds < 0.6 || blob.size < 1200 || peak < 0.008) {
      /* Silêncio/curto demais: não gasta cota de transcrição à toa. */
      showError("Não ouvi nada. Toque no orbe e fale perto do microfone.");
      return;
    }
    transcribeAndSend(blob, mime, turn);
  }

  /* ----- transcrição → chat existente → resposta → TTS ----- */
  function transcribeAndSend(blob, mime, turn) {
    setState("transcribing");
    var form = new FormData();
    form.append("file", blob, "voz." + extFor(mime));
    form.append("lang", "pt");
    voice.abort = new AbortController();
    fetch(API + "/media/transcribe", {
      method: "POST", credentials: "same-origin",
      headers: { "X-Requested-With": "PandoraAstra" },
      body: form, signal: voice.abort.signal,
    }).then(function (resp) {
      return resp.json().catch(function () { return null; })
        .then(function (data) {
          if (!resp.ok) throw new Error(errMessage(data, resp.status));
          return data;
        });
    }).then(function (data) {
      if (!voice || voice.turn !== turn) return;
      var text = ((data && data.text) || "").trim();
      if (!text) {
        showError("Não entendi o áudio. Toque no orbe e tente de novo, " +
          "falando um pouco mais devagar.");
        return;
      }
      setCaption("user", text);
      setCaption("ai", "");
      sendThroughChat(text, turn);
    }).catch(function (err) {
      if (!voice || voice.turn !== turn) return;
      if (err.name === "AbortError") { setState("idle"); return; }
      showError("Transcrição não funcionou: " + err.message);
    });
  }

  function assistantBubbles() {
    return Array.prototype.slice.call(
      document.querySelectorAll("#messages .msg.assistant"));
  }
  function bubbleText(bubble) {
    var body = bubble && bubble.querySelector(".msg-body");
    return body ? body.textContent.trim() : "";
  }

  function sendThroughChat(text, turn) {
    var input = $("#chat-input");
    var send = $("#chat-send");
    if (!input || !send) {
      showError("A conversa não está aberta. Feche o modo de voz e " +
        "abra a conversa de novo.");
      return;
    }
    if (send.disabled) {
      showError("A Pandora ainda está respondendo. Aguarde terminar " +
        "para falar de novo.");
      return;
    }
    var before = assistantBubbles();
    setState("thinking");
    input.value = text;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    send.click(); /* fluxo existente: bolha, stream, cota, anexos */
    waitForAnswer(before, turn);
  }

  function waitForAnswer(before, turn) {
    var deadline = Date.now() + RESPONSE_TIMEOUT_MS;
    var sawBubble = null;
    var check = function () {
      if (!voice || voice.turn !== turn) return;
      var now = assistantBubbles();
      var fresh = now.filter(function (b) { return before.indexOf(b) === -1; });
      var bubble = fresh[fresh.length - 1] || null;
      if (bubble) {
        sawBubble = bubble;
        var partial = bubbleText(bubble);
        if (partial && partial !== "Pensando…") setCaption("ai", partial);
      }
      var stop = $("#chat-stop");
      var send = $("#chat-send");
      var generating = (stop && !stop.hidden) || (send && send.disabled);
      if (!generating && sawBubble && sawBubble.isConnected) {
        var answer = bubbleText(sawBubble);
        if (answer && answer !== "Pensando…") {
          setCaption("ai", answer);
          speak(answer, turn);
          return;
        }
      }
      if (!generating && sawBubble && !sawBubble.isConnected &&
          Date.now() > deadline - RESPONSE_TIMEOUT_MS + 4000) {
        /* Bolha removida sem resposta (erro HTTP já avisado no chat). */
        showError("A IA não respondeu desta vez — veja o aviso na conversa " +
          "e toque no orbe para tentar de novo.");
        return;
      }
      if (!generating && !sawBubble && Date.now() > deadline - RESPONSE_TIMEOUT_MS + 4000) {
        /* Enviou, não gerou e nenhuma bolha nova: erro já avisado no chat. */
        showError("A IA não respondeu desta vez — veja o aviso na conversa " +
          "e toque no orbe para tentar de novo.");
        return;
      }
      if (Date.now() > deadline) {
        showError("A resposta demorou demais. Ela pode continuar na " +
          "conversa; feche o modo de voz para acompanhar por lá.");
        return;
      }
      voice._waitId = setTimeout(check, 350);
    };
    voice._waitId = setTimeout(check, 500);
  }

  function cleanForSpeech(text) {
    return text
      .replace(/```[\s\S]*?```/g, " (trecho de código na conversa) ")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/[#>*_`|]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function speak(answer, turn) {
    var clean = cleanForSpeech(answer);
    if (!clean) { setState("idle"); return; }
    var truncated = clean.length > TTS_MAX_CHARS;
    setState("thinking", "Preparando a voz…");
    voice.abort = new AbortController();
    fetch(API + "/media/tts", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json",
                 "X-Requested-With": "PandoraAstra" },
      body: JSON.stringify({ text: clean.slice(0, TTS_MAX_CHARS),
                             lang: "pt-BR" }),
      signal: voice.abort.signal,
    }).then(function (resp) {
      if (!resp.ok) {
        return resp.json().catch(function () { return null; })
          .then(function (data) {
            throw new Error(errMessage(data, resp.status));
          });
      }
      return resp.blob();
    }).then(function (blob) {
      if (!voice || voice.turn !== turn) return;
      voice.audioUrl = URL.createObjectURL(blob);
      voice.audio = new Audio(voice.audioUrl);
      voice.audio.addEventListener("ended", function () {
        stopAudio();
        if (!voice || voice.turn !== turn) return;
        var cont = $("[data-vm-continue]", voice.root);
        if (cont && cont.checked) startListening();
        else setState("idle", "Toque no orbe para falar de novo");
      });
      voice.audio.addEventListener("error", function () {
        stopAudio();
        if (voice && voice.turn === turn) {
          showError("Não foi possível tocar a voz. A resposta está na legenda e na conversa.");
        }
      });
      setState("speaking",
        truncated ? "Falando o começo da resposta — o texto completo está na conversa"
                  : undefined);
      return voice.audio.play();
    }).catch(function (err) {
      if (!voice || voice.turn !== turn) return;
      if (err.name === "AbortError") { setState("idle"); return; }
      showError("A resposta chegou, mas a voz não funcionou: " + err.message +
        " Leia na legenda ou na conversa.");
    });
  }

  function stopAudio() {
    if (!voice) return;
    if (voice.audio) { voice.audio.pause(); voice.audio = null; }
    if (voice.audioUrl) {
      URL.revokeObjectURL(voice.audioUrl);
      voice.audioUrl = null;
    }
  }

  /* ----- interromper / fechar ----- */
  function interrupt() {
    if (!voice) return;
    voice.turn += 1; /* invalida callbacks do turno atual */
    if (voice.state === "listening") { stopListening(true); return; }
    if (voice.abort) voice.abort.abort();
    clearTimeout(voice._waitId);
    if (voice.state === "thinking") {
      var stop = $("#chat-stop");
      if (stop && !stop.hidden) stop.click(); /* para a geração existente */
    }
    stopAudio();
    setState("idle", "Interrompido. Toque no orbe para falar");
  }

  function closeVoice(silent) {
    if (!voice) return;
    var wasThinking = voice.state === "thinking";
    voice.turn += 1;
    clearTimeout(voice._waitId);
    if (voice.recorder && voice.recorder.state !== "inactive") {
      voice.discard = true;
      try { voice.recorder.stop(); } catch (e) { /* já parado */ }
    }
    if (voice.abort) voice.abort.abort();
    stopAudio();
    stopMic();
    document.removeEventListener("keydown", voiceKeydown, true);
    var invoker = voice.invoker;
    voice.root.remove();
    voice = null;
    if (wasThinking && !silent) {
      toast("Modo de voz fechado — a resposta continua na conversa.");
    }
    if (!silent && invoker && invoker.isConnected) invoker.focus();
  }

  /* API mínima p/ outras frentes/harness; sem expor ids nem estado interno. */
  window.PandoraVoiceMode = {
    openVoice: function () { openVoice(null); },
    openCamera: function () {
      var btn = $("[data-vm-injected='camera']");
      if (btn) openCamera(btn);
    },
    close: function () { closeVoice(true); closeCamera(true); },
  };
})();
