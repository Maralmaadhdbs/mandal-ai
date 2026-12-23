// Decides who is talking. The customer is close to the microphone, so people and television behind them
// are quieter: once the customer has spoken, only sound near the customer's own loudness counts as speech.
const NEAR = 0.25;      // part of the customer's loudness that still counts, so quiet word endings are kept
const MIN_SPEECH = 250; // milliseconds of sound before it is taken for speech

// The loudness that all but the loudest fifth stay under. A clap or a cough hardly moves it.
const usual = levels => [...levels].sort((a, b) => a - b)[Math.floor(levels.length * 0.8)] || 0;

// Call hear(level, now) every few hundredths of a second. `spoken` and `last` are in milliseconds.
function Ear(begin) {
  const ear = { spoken: 0, last: begin, hear, loudness: () => usual(levels) }, levels = [];
  let floor = 0.01, before = begin;
  function hear(v, now) {
    const talking = ear.spoken > MIN_SPEECH, base = talking ? Math.max(0.006, floor * 1.7) : Math.max(0.01, floor * 3);
    if (v > base) levels.push(v);
    if (v > base && (!talking || v > usual(levels) * NEAR)) { ear.spoken += now - before; ear.last = now; }
    else if (!talking) floor = floor * 0.95 + v * 0.05; // follow the room noise
    before = now;
  }
  return ear;
}

// Notices the customer starting to talk while an answer is being read aloud. The microphone also picks up some
// of the speaker, so the first moments of the answer are used to learn how much of it leaks through.
function Interruption(loudness) {
  const LEARN = 800, ENOUGH = 350, recent = [];
  let begin = null, before = 0, heard = 0, played = 0, quiet = 0;
  const cut = { spoken: 0, hear };
  function hear(v, out, now) {
    begin ??= before = now;
    recent.push([now, out]);
    while (now - recent[0][0] > 400) recent.shift(); // echo arrives a little after the sound
    const step = now - before;
    before = now;
    if (now - begin < LEARN) { heard = Math.max(heard, v); played = Math.max(played, out); return false; }
    const echo = played > 0.001 ? heard / played * Math.max(...recent.map(r => r[1])) : heard;
    if (v > Math.max(0.02, loudness * 0.6, echo * 2.5)) { cut.spoken += step; quiet = 0; }
    else if ((quiet += step) > 200) cut.spoken = 0;
    return cut.spoken > ENOUGH;
  }
  return cut;
}

// Cuts off the silence before and after, and turns the sound far down wherever the customer is not talking, so voices behind them are not written down.
function onlySpeaker(x, rate) {
  const size = Math.round(rate * 0.02), pad = 15, levels = []; // 20 ms pieces, 300 ms kept around speech
  for (let i = 0; i < x.length; i += size) {
    let sum = 0;
    const end = Math.min(i + size, x.length);
    for (let j = i; j < end; j++) sum += x[j] * x[j];
    levels.push(Math.sqrt(sum / (end - i)));
  }
  const near = usual(levels.filter(v => v > 0.006)) * NEAR, keep = new Uint8Array(levels.length);
  levels.forEach((v, i) => { if (v > near) keep.fill(1, Math.max(0, i - pad), i + pad + 1); });
  const first = keep.indexOf(1), last = keep.lastIndexOf(1);
  if (first < 0) return x;
  let gain = keep[0] ? 1 : 0.05;
  return x.map((s, i) => { gain += ((keep[Math.floor(i / size)] ? 1 : 0.05) - gain) * 0.01; return s * gain; }).subarray(first * size, (last + 1) * size);
}

if (typeof module !== "undefined") module.exports = { Ear, Interruption, onlySpeaker, MIN_SPEECH }; // for the tests
