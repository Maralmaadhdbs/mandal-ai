// Hands-free conversation: listen -> transcribe -> answer -> speak -> listen again.
// Uses ask(text, voice) and lastSpeech() from app.js, Ear and onlySpeaker from ear.js.
const Voice = (() => {
  const SILENCE = 1400, WAIT = 15000, MAX = 30000; // milliseconds
  const MIC_ERRORS = {
    NotAllowedError: "Микрофон хаалттай байна. Хаягийн мөрний зүүн талын дүрс дээр дарж Microphone-ийг Allow болгоод хуудсаа дахин ачаална уу. Болохгүй бол Windows-ийн Settings › Privacy & security › Microphone-ийг асаана уу.",
    NotFoundError: "Микрофон олдсонгүй. Чихэвч эсвэл микрофоноо залгаад дахин дарна уу.",
    NotReadableError: "Микрофоныг өөр програм ашиглаж байна. Тэр програмаа хаагаад дахин дарна уу.",
  };
  const UNREAD = "Хариултыг дуугаар уншиж чадсангүй. Дуу гаргах үнэгүй эрх түр дууссан байж магадгүй. Хариултаа дэлгэцээс уншаад, үргэлжлүүлэн ярьж болно.";
  const el = id => document.getElementById(id);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let ctx, mic, meter, on = false, turn = 0, stopPlaying = null, sendNow = false;

  const show = (state, text) => { el("voice").dataset.state = state; el("vtext").textContent = text; el("vskip").hidden = state !== "speak"; el("vsend").hidden = state !== "listen"; };

  function level() {
    const data = new Float32Array(meter.fftSize);
    meter.getFloatTimeDomainData(data);
    return Math.sqrt(data.reduce((sum, x) => sum + x * x, 0) / data.length);
  }

  // Writes the words on screen while they are being said, using the browser's own recogniser.
  // It is only a preview: the question that gets asked comes from /api/transcribe.
  // Phones give the microphone to one listener at a time, so there it would silence the recording.
  // Edge is left out because its recogniser got nearly every Mongolian word wrong when tried.
  function captions() {
    const Recogniser = window.SpeechRecognition || window.webkitSpeechRecognition;
    el("vlive").textContent = "";
    if (!Recogniser || /Android|iPhone|iPad|Edg\//.test(navigator.userAgent)) return () => {};
    const r = new Recogniser(), started = performance.now();
    let live = true, before = "", now = "";
    r.lang = "mn-MN"; r.continuous = r.interimResults = true;
    r.onresult = e => {
      if (!live) return;
      now = [...e.results].map(x => x[0].transcript.trim()).join(" ");
      el("vlive").textContent = `${before} ${now}`.trim(); el("vlive").scrollTop = 1e6;
    };
    r.onerror = e => { if (e.error !== "no-speech") live = false; }; // unsupported or offline: carry on without it
    const begin = () => { try { r.start(mic.getAudioTracks()[0]); } catch { live = false; } };
    r.onend = () => { if (live && performance.now() - started < MAX) { before = `${before} ${now}`.trim(); now = ""; setTimeout(() => live && begin(), 200); } };
    begin();
    return () => { live = false; try { r.abort(); } catch { /* never started */ } };
  }

  // Records until the speaker pauses. Returns null when nobody spoke.
  async function listen(mine) {
    show("listen", "Сонсож байна… ярина уу");
    const rec = new MediaRecorder(mic), parts = [], ended = new Promise(r => rec.onstop = r);
    rec.ondataavailable = e => parts.push(e.data);
    rec.start();
    const quiet = captions();
    const begin = performance.now(), ear = Ear(begin);
    sendNow = false;
    while (on && mine === turn) {
      await sleep(40);
      const now = performance.now(), v = level();
      el("vdot").style.transform = `scale(${1 + Math.min(v * 12, 1)})`;
      ear.hear(v, now);
      if (ear.spoken > MIN_SPEECH && (sendNow || now - ear.last > SILENCE)) break;
      if (ear.spoken <= MIN_SPEECH && now - begin > WAIT) break;
      if (now - begin > MAX) break;
    }
    quiet(); rec.stop(); await ended;
    return on && mine === turn && ear.spoken > MIN_SPEECH ? new Blob(parts, { type: rec.mimeType }) : null;
  }

  // Browsers record in different formats, so everything is sent as 16 kHz mono WAV.
  async function wav(blob) {
    const audio = await ctx.decodeAudioData(await blob.arrayBuffer());
    const off = new OfflineAudioContext(1, Math.ceil(audio.duration * 16000), 16000), src = off.createBufferSource();
    src.buffer = audio; src.connect(off.destination); src.start();
    const x = onlySpeaker((await off.startRendering()).getChannelData(0), 16000), v = new DataView(new ArrayBuffer(44 + x.length * 2));
    const str = (at, s) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
    str(0, "RIFF"); v.setUint32(4, 36 + x.length * 2, true); str(8, "WAVEfmt "); v.setUint32(16, 16, true);
    v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 16000, true); v.setUint32(28, 32000, true);
    v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, x.length * 2, true);
    const gain = Math.min(12, 0.9 / Math.max(0.001, x.reduce((m, s) => Math.max(m, Math.abs(s)), 0))); // quiet voices
    x.forEach((s, i) => v.setInt16(44 + i * 2, s * gain * 32767, true));
    return new Blob([v], { type: "audio/wav" });
  }

  async function check(res) {
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "Серверт холбогдож чадсангүй.");
    return res;
  }

  // Plays 24 kHz PCM while it is still arriving.
  async function speak(mine) {
    const stop = new AbortController(), sources = new Set();
    let skipped = false;
    stopPlaying = () => { skipped = true; stop.abort(); sources.forEach(s => s.stop()); };
    try {
      const res = await check(await fetch("/api/speak", { method: "POST", signal: stop.signal,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(lastSpeech()) }));
      const reader = res.body.getReader();
      let at = 0, rest = new Uint8Array(0);
      for (;;) {
        const { done, value } = await reader.read();
        if (done || !on || mine !== turn) break;
        const bytes = new Uint8Array(rest.length + value.length); bytes.set(rest); bytes.set(value, rest.length);
        const n = bytes.length >> 1; rest = bytes.slice(n * 2); // a chunk can end in the middle of a sample
        if (!n) continue;
        const pcm = new DataView(bytes.buffer), buf = ctx.createBuffer(1, n, 24000), out = buf.getChannelData(0);
        for (let i = 0; i < n; i++) out[i] = pcm.getInt16(i * 2, true) / 32768;
        const src = ctx.createBufferSource(); src.buffer = buf; src.connect(ctx.destination);
        if (!at) show("speak", "Хариулж байна…");
        at = Math.max(at, ctx.currentTime + 0.08); src.start(at); at += buf.duration;
        sources.add(src); src.onended = () => sources.delete(src);
      }
      while (sources.size && !skipped && on && mine === turn) await sleep(60);
    } catch (e) { if (!skipped) throw e; }
    finally { stopPlaying = null; }
  }

  async function loop() {
    const mine = ++turn;
    try {
      while (on && mine === turn) {
        const clip = await listen(mine);
        if (!on || mine !== turn) return;
        if (!clip) return stop("Дуу сонсогдсонгүй. Дахин ярих бол «Ярих» товчийг дарна уу.");
        show("think", "Ойлгож байна…");
        const { text } = await (await check(await fetch("/api/transcribe", { method: "POST", body: await wav(clip) }))).json();
        if (!on || mine !== turn) return;
        if (!text) { show("think", "Сайн сонсогдсонгүй, дахин хэлнэ үү."); await sleep(1200); continue; }
        el("vlive").textContent = ""; // the question now stands in the chat
        show("think", "Хариулт бэлдэж байна…");
        if (!await ask(text, true)) return stop();
        if (!on || mine !== turn) return;
        try { await speak(mine); notice(""); }
        catch { if (mine === turn) notice(UNREAD); } // the written answer is on the page, so the conversation goes on
        await sleep(200); // let the speaker fall silent before listening
      }
    } catch (e) { if (mine === turn) stop(e.message || "Дуут яриа тасарлаа. Дахин оролдоно уу."); }
  }

  async function start() {
    try {
      ctx = new AudioContext(); // must be created by the click, otherwise browsers block sound
      mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, voiceIsolation: true, channelCount: 1 } });
    } catch (e) { ctx?.close(); return notice(MIC_ERRORS[e.name] || `Микрофон нээгдсэнгүй (${e.name}).`); }
    meter = ctx.createAnalyser(); meter.fftSize = 1024; ctx.createMediaStreamSource(mic).connect(meter);
    on = true; notice(""); el("voice").hidden = false; el("mic").hidden = true; loop();
  }

  function stop(message = "") {
    if (!on) return;
    on = false; turn++; stopPlaying?.(); mic.getTracks().forEach(t => t.stop()); ctx.close();
    el("voice").hidden = true; el("mic").hidden = false; notice(message);
  }

  const notice = text => { el("vnote").textContent = text; el("vnote").hidden = !text; };

  async function init() {
    const health = await (await fetch("/api/health")).json();
    if (!health.voice || !navigator.mediaDevices || !window.MediaRecorder) return;
    el("mic").hidden = false; el("mic").onclick = start; el("vstop").onclick = () => stop(); el("vskip").onclick = () => stopPlaying?.(); el("vsend").onclick = () => { sendNow = true; };
  }
  init().catch(() => {});
  return { stop };
})();
