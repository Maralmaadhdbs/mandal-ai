// Chat page. Conversations are kept in this browser only (localStorage).
const $ = id => document.getElementById(id), log = $("log"), q = $("q");
const STORE = "mandal.chats", MAX_CHATS = 50;
const URGENT = ["Осол гарсан уу?", "Одоо юу хийх, хаашаа залгахыг хэлж өгнө", "Осол болчихлоо, одоо яах вэ?"];
const TOPICS = [
  ["Автомашины даатгал", "Машины даатгалд ямар үед нөхөн төлбөр олгохгүй вэ?"],
  ["Гадаад аяллын даатгал", "Гадаад аяллын даатгал юу юуг хамгаалдаг вэ?"],
  ["Дотоод аяллын даатгал", "Дотоод аяллын даатгалын багцууд юугаараа ялгаатай вэ?"],
  ["Хүүхдийн даатгал", "Хүүхдийн даатгалын багцууд юугаараа ялгаатай вэ?"],
  ["Гэнэтийн ослын даатгал", "Хувь хүний гэнэтийн ослын даатгал жилд хэдэн төгрөг вэ?"],
];

// --- text -----------------------------------------------------------------
const esc = s => s.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inline = s => esc(s).replace(/&lt;br\s*\/?&gt;/gi, "<br>").replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(^|\s)\*([^*\s][^*]*)\*(?=\s|$)/g, "$1<i>$2</i>");
function render(md) { // small Markdown subset; everything is escaped first
  let out = "", list = "", table = [];
  const closeList = () => { if (list) { out += `</${list}>`; list = ""; } };
  const closeTable = () => {
    if (!table.length) return;
    const rows = table.filter(r => !/^[\s|:-]+$/.test(r)).map(r => r.trim().replace(/^\||\|$/g, "").split("|"));
    out += '<div class="table"><table>' + rows.map((r, i) => "<tr>" + r.map(c => i ? `<td>${inline(c.trim())}</td>` : `<th>${inline(c.trim())}</th>`).join("") + "</tr>").join("") + "</table></div>";
    table = [];
  };
  for (const line of md.split("\n")) {
    if ((line.match(/\|/g) || []).length > 1 || (table.length && line.includes("|"))) { closeList(); table.push(line); continue; }
    closeTable();
    const m = line.match(/^\s*(?:([-*•])|(\d+)[.)])\s+(.*)/);
    if (m) {
      const t = m[1] ? "ul" : "ol";
      if (list !== t) { closeList(); out += t === "ol" ? `<ol start="${+m[2]}">` : "<ul>"; list = t; }
      out += `<li>${inline(m[3])}</li>`;
    } else if (line.trim()) { closeList(); out += `<p>${inline(line.replace(/^#+\s*/, ""))}</p>`; }
  }
  closeList(); closeTable();
  return out;
}

// --- saved chats ------------------------------------------------------------
const fresh = () => ({ id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), title: "", at: Date.now(), session: null, turns: [] });
let chats = read(), chat = fresh();

function read() {
  try { const v = JSON.parse(localStorage.getItem(STORE)); return Array.isArray(v) ? v.filter(c => c && c.id && Array.isArray(c.turns)) : []; }
  catch { return []; }
}
function write(next) {
  chats = next.sort((a, b) => b.at - a.at).slice(0, MAX_CHATS);
  const plain = chats.map(c => ({ ...c, turns: c.turns.filter(t => t.done).map(({ q, a, sources, done }) => ({ q, a, sources, done })) }));
  try { localStorage.setItem(STORE, JSON.stringify(plain)); } catch { /* storage is full or switched off: the open chat still works */ }
  drawList();
}
// Other tabs may have saved in the meantime, so only this chat is replaced.
const save = c => write([c, ...read().filter(x => x.id !== c.id)]);

function drawList() {
  const midnight = new Date().setHours(0, 0, 0, 0), day = 864e5;
  const group = at => at >= midnight ? "Өнөөдөр" : at >= midnight - day ? "Өчигдөр" : at >= midnight - 7 * day ? "Сүүлийн 7 хоног" : "Өмнөх";
  let last = "";
  $("list").replaceChildren();
  $("clear").hidden = !chats.length;
  if (!chats.length) $("list").innerHTML = "<p>Асуулт асуухад чат энд хадгалагдана.</p>";
  for (const c of chats) {
    if (group(c.at) !== last) { last = group(c.at); const h = document.createElement("h2"); h.textContent = last; $("list").append(h); }
    const row = document.createElement("div"), go = document.createElement("button"), del = document.createElement("button");
    row.className = "chat" + (c.id === chat.id ? " open" : "");
    go.type = del.type = "button"; go.className = "go"; del.className = "del";
    go.textContent = go.title = c.title; if (c.id === chat.id) go.setAttribute("aria-current", "page");
    del.setAttribute("aria-label", `Устгах: ${c.title}`); del.title = "Устгах";
    del.innerHTML = '<svg viewBox="0 0 24 24"><path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/></svg>';
    go.onclick = () => open(c); del.onclick = () => remove([c]);
    row.append(go, del); $("list").append(row);
  }
}

let undo = 0;
function remove(gone) {
  const ids = new Set(gone.map(c => c.id));
  write(read().filter(c => !ids.has(c.id)));
  if (ids.has(chat.id)) open(fresh());
  const t = $("toast"); t.hidden = false; clearTimeout(undo);
  t.firstElementChild.textContent = gone.length > 1 ? "Бүх чат устлаа." : "Чат устлаа.";
  t.lastElementChild.onclick = () => { t.hidden = true; write([...gone, ...read()]); };
  undo = setTimeout(() => t.hidden = true, 7000);
}

// --- conversation -------------------------------------------------------------
const activeSession = () => chat.session;
const pending = c => c.turns.some(t => t.busy);
const down = () => { const m = document.querySelector("main"); m.scrollTop = m.scrollHeight; };
const add = (cls, html = "") => { const d = document.createElement("div"); d.className = cls; d.innerHTML = html; log.append(d); return d; };

function open(c) {
  if (typeof Voice !== "undefined") Voice.stop();
  chat = c; log.replaceChildren(); menu(false);
  try { sessionStorage.setItem("open", c.id); } catch { /* not essential */ }
  c.turns.length ? c.turns.forEach(show) : hello();
  refresh(); c.turns.length ? down() : document.querySelector("main").scrollTop = 0; if (matchMedia("(min-width:821px)").matches) q.focus();
}
function refresh() { $("title").textContent = chat.title || "Шинэ чат"; $("send").disabled = pending(chat); drawList(); }

function hello() {
  const box = add("hello", "<h2>Сайн байна уу! Юу мэдэхийг хүсэж байна?</h2><p>Мандал даатгалын бүтээгдэхүүн, хамгаалалт, нөхөн төлбөрийн талаар mandal.mn-д байгаа мэдээллээр хариулна.</p>");
  const item = (cls, title, text, ask_) => {
    const b = document.createElement("button"); b.type = "button"; b.className = cls;
    b.innerHTML = `<b>${esc(title)}</b><span>${esc(text)}</span>`; b.onclick = () => ask(ask_); box.append(b);
  };
  item("urgent", ...URGENT); TOPICS.forEach(([t, text]) => item("topic", t, text, text));
}
function show(t) { add("me", esc(t.q)); t.el = add("bot"); draw(t); }
function draw(t) {
  if (!t.el?.isConnected) return; // another chat is open; the answer is still collected and saved
  t.el.innerHTML = t.a ? render(t.a) : t.error ? "" : '<p class="wait">Мэдээлэл шалгаж байна…</p>';
  if (t.error) t.el.insertAdjacentHTML("beforeend", `<p class="err">${esc(t.error)}</p>`);
  const links = (t.sources || []).filter(s => /^https:\/\//.test(s.url));
  if (links.length) {
    const s = document.createElement("div"); s.className = "src"; s.append("Эх сурвалж:");
    links.forEach(x => { const a = document.createElement("a"); a.href = x.url; a.target = "_blank"; a.rel = "noopener"; a.textContent = x.title; s.append(a); });
    t.el.append(s);
  }
  down();
}

async function ask(text, voice = false) { // true when an answer arrived
  text = text.trim(); const own = chat;
  if (!text || pending(own)) return false;
  // Sent every time; the server uses it only when it no longer remembers the session.
  const history = own.turns.filter(t => t.done).slice(-8).map(t => ({ question: t.q.slice(0, 2000), answer: t.a.slice(0, 8000) }));
  const t = { q: text, a: "", sources: [], busy: true };
  if (!own.turns.length) log.replaceChildren();
  own.turns.push(t); own.title ||= text.length > 70 ? text.slice(0, 70) + "…" : text;
  show(t); refresh();
  try {
    const r = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: text, session_id: own.session, voice, history }) });
    if (!r.ok) throw 0;
    const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { done, value } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const e = JSON.parse(buf.slice(6, i)); buf = buf.slice(i + 2);
        if (e.type === "session") own.session = e.session_id;
        else if (e.type === "text") { t.a += e.text; draw(t); }
        else if (e.type === "error") t.error = e.text;
        else if (e.type === "done") { t.done = true; t.sources = e.sources; }
      }
    }
    if (!t.done && !t.error) throw 0;
  } catch { t.error = "Серверт холбогдож чадсангүй. Дахин оролдоно уу."; }
  t.busy = false; own.at = Date.now(); draw(t);
  if (t.done) save(own);
  if (own === chat) { refresh(); if (!voice) q.focus(); }
  return !!t.done;
}

// --- controls -------------------------------------------------------------------
function menu(on) { document.body.classList.toggle("menu", on); $("shade").hidden = !on; $("menu").setAttribute("aria-expanded", on); if (on) $("new").focus(); }
$("menu").onclick = () => menu(true); $("shade").onclick = () => menu(false);
document.onkeydown = e => { if (e.key === "Escape" && document.body.classList.contains("menu")) { menu(false); $("menu").focus(); } };
$("new").onclick = () => open(fresh());
$("clear").onclick = () => remove(read());
$("f").onsubmit = e => { e.preventDefault(); if (pending(chat)) return; const t = q.value; q.value = ""; q.style.height = ""; ask(t); };
q.onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("f").requestSubmit(); } };
q.oninput = () => { q.style.height = "auto"; q.style.height = q.scrollHeight + "px"; };
window.onstorage = e => { if (e.key === STORE) { chats = read().map(c => c.id === chat.id ? chat : c); drawList(); } };
let before = null; try { before = sessionStorage.getItem("open"); } catch { /* not essential */ }
open(chats.find(c => c.id === before) || chat);
