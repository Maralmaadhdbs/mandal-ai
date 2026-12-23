// Hands-free conversation on its own screen: listen -> transcribe -> answer -> speak -> listen again.
// The customer can cut in while an answer is being read.
// Uses ask(text, voice) and lastSpeech() from app.js, Ear, Interruption and onlySpeaker from ear.js.
const Voice = (() => {
  const SILENCE = 1400, EARLY = 450, WAIT = 60000, MAX = 30000; // milliseconds
  const MIC_ERRORS = {
    NotAllowedError: "Микрофон хаалттай байна. Хаягийн мөрний зүүн талын дүрс дээр дарж Microphone-ийг Allow болгоод хуудсаа дахин ачаална уу. Болохгүй бол Windows-ийн Settings › Privacy & security › Microphone-ийг асаана уу.",
    NotFoundError: "Микрофон олдсонгүй. Чихэвч эсвэл микрофоноо залгаад дахин дарна уу.",
    NotReadableError: "Микрофоныг өөр програм ашиглаж байна. Тэр програмаа хаагаад дахин дарна уу.",
  };
  const UNREAD = "Хариултыг дуугаар уншиж чадсангүй. Дуу гаргах үнэгүй эрх түр дууссан байж магадгүй. Хариултаа дэлгэцээс уншаад, үргэлжлүүлэн ярьж болно.";
  const el = id => document.getElementById(id);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let ctx, mic, meter, player, awake, on = false, muted = false, turn = 0, stopPlaying = null, sendNow = false, loudness = 0;

  function show(state, text) {
    if (muted && state === "listen") { state = "mute"; text = "Микрофон хаалттай байна"; }
    el("voice").dataset.state = state; el("vtext").textContent = text; move(0);
    el("vact").hidden = state !== "listen" && state !== "speak"; el("vact").textContent = state === "speak" ? "Таслах" : "Асуух";
  }
  const move = v => el("voice").style.setProperty("--v", Math.min(1, v * 5).toFixed(2)); // the ball follows the voice
  const act = () => { if (stopPlaying) stopPlaying(); else sendNow = true; };

  function level(of = meter) {
    const data = new Float32Array(of.fftSize);
    of.getFloatTimeDomainData(data);
    return Math.sqrt(data.reduce((sum, x) => sum + x * x, 0) / data.length);
  }

  function record() {
    const rec = new MediaRecorder(mic), parts = [], ended = new Promise(r => rec.onstop = r);
    rec.ondataavailable = e => parts.push(e.data);
    rec.start();
    const soFar = () => new Promise(r => { rec.addEventListener("dataavailable", () => r(new Blob(parts, { type: rec.mimeType })), { once: true }); rec.requestData(); });
    return { soFar, stop: async () => { if (rec.state !== "inactive") rec.stop(); await ended; return new Blob(parts, { type: rec.mimeType }); } };
  }

  const hear = async clip => (await (await check(await fetch("/api/transcribe", { method: "POST", body: await wav(clip) }))).json()).text;

  // Records until the speaker pauses. Returns null when nobody spoke, otherwise a function that gives the words.
  // Recognition starts at the beginning of the pause; its result counts only if the speaker did not go on.
  // `cutIn`: a recording that began when the customer started talking over the answer.
  async function listen(mine, cutIn) {
    show("listen", "Сонсож байна… ярина уу");
    const rec = cutIn?.rec || record();
    const ear = Ear(performance.now());
    let early = null, tries = 0;
    let begin = performance.now(), started = begin, wasMuted = muted;
    if (cutIn) ear.spoken = cutIn.spoken;
    sendNow = false;
    while (on && mine === turn) {
      await sleep(40);
      const now = performance.now(), v = level();
      move(v);
      if (wasMuted !== muted) { wasMuted = muted; show("listen", "Сонсож байна… ярина уу"); }
      ear.hear(v, now);
      const talking = ear.spoken > MIN_SPEECH;
      if (!talking && muted) { begin = now; continue; } // a closed microphone may stay closed
      if (early && early.last !== ear.last) early = null;
      if (talking && !early && tries < 3 && now - ear.last > EARLY) {
        tries++; early = { last: ear.last, text: rec.soFar().then(hear) };
        early.text.catch(() => {}); // the whole recording is tried instead
      }
      if (talking && (sendNow || now - ear.last > SILENCE)) break;
      if (!talking) { sendNow = false; if (now - begin > WAIT) break; started = now; }
      if (talking && now - started > MAX) break;
    }
    const clip = await rec.stop();
    if (!on || mine !== turn || ear.spoken <= MIN_SPEECH) return null;
    loudness = ear.loudness();
    const head = early?.last === ear.last ? early.text : null;
    return () => head ? head.then(text => text || hear(clip), () => hear(clip)) : hear(clip);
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

  // The parts of one answer. Each is requested as soon as its text is there, so the next is ready when one ends.
  function speeches() {
    const stop = new AbortController(), list = [];
    let ended = false, wake = () => {};
    return {
      stop,
      say(part) {
        const sound = fetch("/api/speak", { method: "POST", signal: stop.signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(part) }).then(check);
        sound.catch(() => {}); // reported when its turn comes
        list.push(sound); wake();
      },
      end() { ended = true; wake(); },
      async get(i) { while (list.length <= i && !ended) await new Promise(r => wake = r); return list[i]; },
    };
  }

  // Plays 24 kHz PCM while it is still arriving. Returns the recording when the customer cuts in.
  async function speak(mine, parts) {
    const { stop } = parts, sources = new Set(), cut = Interruption(loudness);
    let skipped = false, rec = null, cutIn = null, playing = true;
    async function watch() {
      while (playing && !skipped && on && mine === turn) {
        await sleep(40);
        const out = level(player);
        move(out);
        const cutting = cut.hear(level(), out, performance.now());
        if (cut.spoken && !rec) rec = record(); // from the first sound, so the first word is not lost
        else if (!cut.spoken && rec) { rec.stop(); rec = null; }
        if (cutting) { cutIn = { rec, spoken: cut.spoken }; rec = null; stopPlaying?.(); }
      }
    }
    stopPlaying = () => { skipped = true; stop.abort(); sources.forEach(s => s.stop()); };
    try {
      let at = 0, rest = new Uint8Array(0), reader = null;
      for (let part = 0; on && mine === turn;) {
        if (!reader) {
          const res = await parts.get(part++);
          if (!res) break; // that was the last part
          reader = res.body.getReader(); rest = new Uint8Array(0);
        }
        const { done, value } = await reader.read();
        if (done) { reader = null; continue; }
        if (!on || mine !== turn) break;
        const bytes = new Uint8Array(rest.length + value.length); bytes.set(rest); bytes.set(value, rest.length);
        const n = bytes.length >> 1; rest = bytes.slice(n * 2); // a chunk can end in the middle of a sample
        if (!n) continue;
        const pcm = new DataView(bytes.buffer), buf = ctx.createBuffer(1, n, 24000), out = buf.getChannelData(0);
        for (let i = 0; i < n; i++) out[i] = pcm.getInt16(i * 2, true) / 32768;
        const src = ctx.createBufferSource(); src.buffer = buf; src.connect(player);
        if (!at) { show("speak", "Хариулж байна… дундуур нь ярьж болно"); watch(); }
        at = Math.max(at, ctx.currentTime + 0.08); src.start(at); at += buf.duration;
        sources.add(src); src.onended = () => sources.delete(src);
      }
      while (sources.size && !skipped && on && mine === turn) await sleep(60);
    } catch (e) { if (!skipped) throw e; }
    finally { stopPlaying = null; playing = false; rec?.stop(); }
    return cutIn;
  }

  async function loop() {
    const mine = ++turn;
    let cutIn = null;
    try {
      while (on && mine === turn) {
        const clip = await listen(mine, cutIn);
        cutIn = null;
        if (!on || mine !== turn) return;
        if (!clip) return stop("Дуу сонсогдсонгүй. Дахин ярих бол «Ярих» товчийг дарна уу.");
        show("think", "Ойлгож байна…");
        const text = await clip();
        if (!on || mine !== turn) return;
        if (!text) { show("think", "Сайн сонсогдсонгүй, дахин хэлнэ үү."); await sleep(1200); continue; }
        show("think", "Хариулт бэлдэж байна…");
        const parts = speeches(), spoken = speak(mine, parts);
        spoken.catch(() => {}); // handled below, once the answer is complete
        const answered = await ask(text, true, parts.say);
        parts.end();
        if (!answered) { parts.stop.abort(); return mine === turn ? stop() : undefined; }
        if (!on || mine !== turn) return;
        // Like a phone call, the screen shows no words; question and answer are in the chat afterwards.
        try { cutIn = await spoken; notice(""); el("vsaid").textContent = ""; }
        catch { if (mine === turn) { notice(UNREAD); el("vsaid").textContent = lastSpeech()?.text || ""; } } // the written answer is on the page, so the conversation goes on
        if (!cutIn) await sleep(200); // let the speaker fall silent before listening
      }
    } catch (e) { if (mine === turn) stop(e.message || "Дуут яриа тасарлаа. Дахин оролдоно уу."); }
  }

  async function start() {
    try {
      ctx = new AudioContext(); // must be created by the click, otherwise browsers block sound
      mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, voiceIsolation: true, channelCount: 1 } });
    } catch (e) { ctx?.close(); return notice(MIC_ERRORS[e.name] || `Микрофон нээгдсэнгүй (${e.name}).`); }
    player = ctx.createAnalyser(); player.fftSize = 1024; player.connect(ctx.destination);
    meter = ctx.createAnalyser(); meter.fftSize = 1024; ctx.createMediaStreamSource(mic).connect(meter);
    on = true; loudness = 0; mute(false); notice(""); el("vsaid").textContent = ""; screen(true);
    navigator.wakeLock?.request("screen").then(lock => { if (on) awake = lock; else lock.release(); }, () => {}); // keeps a phone from going dark
    loop();
  }

  function stop(message = "") {
    if (!on) return;
    on = false; turn++; stopPlaying?.(); mic.getTracks().forEach(t => t.stop()); ctx.close();
    awake?.release(); awake = null; screen(false); notice(message);
  }

  function screen(open) {
    el("voice").hidden = !open;
    el("page").inert = el("side").inert = open;
    (open ? el("vstop") : el("mic")).focus({ preventScroll: true });
  }
  function mute(off) {
    muted = off;
    mic.getAudioTracks().forEach(t => t.enabled = !off);
    const label = off ? "Микрофон нээх" : "Микрофон хаах";
    el("vmute").setAttribute("aria-pressed", off); el("vmute").setAttribute("aria-label", label); el("vmute").title = label;
  }
  // Shown on the talking screen, and under the chat once that screen is closed.
  const notice = text => ["vnote", "vwarn"].forEach(id => { el(id).textContent = text; el(id).hidden = !text; });

  async function init() {
    const health = await (await fetch("/api/health")).json();
    if (!health.voice || !navigator.mediaDevices || !window.MediaRecorder) return;
    el("mic").hidden = false; el("mic").onclick = start; el("vstop").onclick = () => stop();
    el("vact").onclick = el("orb").onclick = act; el("vmute").onclick = () => mute(!muted);
    el("voice").onkeydown = e => { if (e.key === "Escape") stop(); };
  }
  init().catch(() => {});
  return { stop };
})();
