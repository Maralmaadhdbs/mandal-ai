// Chat page. A guest's conversations stay in this browser (localStorage), a signed-in customer's in the account.
const $ = id => document.getElementById(id), log = $("log"), q = $("q");
const STORE = "mandal.chats", MAX_CHATS = 50;
const URGENT = "Осол болчихлоо, одоо яах вэ?";
const TOPICS = [ // title, short text, question, icon
  ["Автомашины даатгал", "Нөхөн төлбөр, хамгаалалт", "Автомашины даатгал юу юуг хамгаалдаг, нөхөн төлбөрийг яаж олгодог вэ?",
    '<path d="M18.900 6A1.500 1.500 0 0 0 17.500 5h-11c-.7 0-1.200.4-1.400 1L3 12v8c0 .6.4 1 1 1h1c.6 0 1-.4 1-1v-1h12v1c0 .6.4 1 1 1h1c.6 0 1-.4 1-1v-8zM6.500 16a1.500 1.500 0 1 1 0-3 1.500 1.500 0 0 1 0 3m11 0a1.500 1.500 0 1 1 0-3 1.500 1.500 0 0 1 0 3M5 11l1.500-4.500h11L19 11z"/>'],
  ["Гадаад аяллын даатгал", "Аяллын хамгаалалт", "Гадаад аяллын даатгал юу юуг хамгаалдаг вэ?",
    '<path transform="rotate(45 12 12)" d="M21 16v-2l-8-5V3.500a1.500 1.500 0 0 0-3 0V9l-8 5v2l8-2.500V19l-2 1.500V22l3.500-1 3.500 1v-1.500L13 19v-5.500z"/>'],
  ["Дотоод аяллын даатгал", "Багц, нөхцөл", "Дотоод аяллын даатгалын багцууд юугаараа ялгаатай, ямар нөхцөлтэй вэ?",
    '<path d="M10 20v-6h4v6h5v-8h3L12 3 2 12h3v8z"/>'],
  ["Хүүхдийн даатгал", "Хамгаалалт, нөхцөл", "Хүүхдийн даатгал юу юуг хамгаалдаг, ямар нөхцөлтэй вэ?",
    '<path fill-rule="evenodd" d="M12 3a9 9 0 0 1 8.600 6.400 2.700 2.700 0 0 1 0 5.200 9 9 0 0 1-17.200 0 2.700 2.700 0 0 1 0-5.200A9 9 0 0 1 12 3m-3.500 7a1.200 1.200 0 1 0 0 2.400 1.200 1.200 0 0 0 0-2.400m7 0a1.200 1.200 0 1 0 0 2.400 1.200 1.200 0 0 0 0-2.400m-7.700 4.500a4.700 4.700 0 0 0 8.400 0zM11 5.200c0 1.600 2.900 1.900 2.900.2h-1c0 .5-.9.4-.9-.2z"/>'],
];
const svg = (inner, solid) => `<svg viewBox="0 0 24 24"${solid ? ' class="solid"' : ""} aria-hidden="true">${inner}</svg>`;
const NEXT = svg('<path d="m10 6 6 6-6 6"/>');

// --- text -----------------------------------------------------------------
const esc = s => s.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inline = s => esc(s).replace(/\\([*_#|`])/g, (_, c) => `&#${c.charCodeAt()};`).replace(/&lt;br\s*\/?&gt;/gi, "<br>").replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(^|\s)\*([^*\s][^*]*)\*(?=\s|$)/g, "$1<i>$2</i>");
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
let account = null; // the name of the signed-in customer
const owner = () => account || "";
const fresh = () => ({ owner: owner(), id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), title: "", at: Date.now(), session: null, turns: [] });
let chats = read(), chat = fresh();

async function api(path, body, method = "POST") {
  const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  const reply = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(reply.error || "Серверт холбогдож чадсангүй. Дахин оролдоно уу."), { status: r.status });
  return reply;
}
function read() { return account ? chats : stored(); }
function stored() {
  try { const v = JSON.parse(localStorage.getItem(STORE)); return Array.isArray(v) ? v.filter(c => c && c.id && Array.isArray(c.turns)) : []; }
  catch { return []; }
}
const plain = c => ({ id: c.id, title: c.title, at: c.at, session: c.session, turns: c.turns.filter(t => t.done).map(({ q, a, sources, done }) => ({ q, a, sources, done })) });
const upload = c => api("/api/chats", plain(c), "PUT").catch(e => { e.status === 401 ? signedOut(e.message) : say("Чат бүртгэлд хадгалагдсангүй. Интернэтээ шалгана уу."); });
function write(next, changed = []) {
  chats = next.sort((a, b) => b.at - a.at).slice(0, MAX_CHATS);
  if (account) { changed.forEach(upload); drawList(); return; }
  try { localStorage.setItem(STORE, JSON.stringify(chats.map(plain))); } catch { /* storage is full or switched off: the open chat still works */ }
  drawList();
}
// Other tabs may have saved in the meantime, so only this chat is replaced.
// An answer that arrives after signing in or out belongs to the person who asked.
const save = c => { if ((c.owner || "") === owner()) write([c, ...read().filter(x => x.id !== c.id)], [c]); };

function when(at) {
  const midnight = new Date().setHours(0, 0, 0, 0), d = new Date(at), two = n => String(n).padStart(2, "0");
  const day = at >= midnight ? "Өнөөдөр" : at >= midnight - 864e5 ? "Өчигдөр" : `${d.getFullYear()}.${two(d.getMonth() + 1)}.${two(d.getDate())}`;
  return `${day}, ${two(d.getHours())}:${two(d.getMinutes())}`;
}
function drawList() {
  $("list").replaceChildren();
  $("clear").hidden = !chats.length;
  if (!chats.length) $("list").innerHTML = "<p>Асуулт асуухад чат энд хадгалагдана.</p>";
  for (const c of chats) {
    const row = document.createElement("div"), go = document.createElement("button"), del = document.createElement("button");
    row.className = "chat" + (c.id === chat.id ? " open" : "");
    go.type = del.type = "button"; go.className = "go"; del.className = "end"; go.title = c.title;
    go.innerHTML = svg('<path d="M12 4a8 8 0 1 1-3.800 15L4 20l1.100-3.900A8 8 0 0 1 12 4M8.500 12h.01M12 12h.01M15.500 12h.01"/>') + `<span><b>${esc(c.title)}</b><small>${when(c.at)}</small></span><i class="end">${NEXT}</i>`;
    if (c.id === chat.id) go.setAttribute("aria-current", "page");
    del.setAttribute("aria-label", `Устгах: ${c.title}`); del.title = "Устгах";
    del.innerHTML = svg('<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/>');
    go.onclick = () => open(c); del.onclick = () => remove([c]);
    row.append(go, del); $("list").append(row);
  }
}

let undo = 0;
const deleted = new Set(); // an answer still arriving must not bring a deleted chat back
function remove(gone) {
  const ids = new Set(gone.map(c => c.id)); ids.forEach(id => deleted.add(id));
  write(read().filter(c => !ids.has(c.id)));
  if (account) ids.forEach(id => api(`/api/chats/${id}`, null, "DELETE").catch(e => say(e.message)));
  if (ids.has(chat.id)) open(fresh());
  const t = $("toast"); t.hidden = false; clearTimeout(undo);
  t.firstElementChild.textContent = gone.length > 1 ? "Бүх чат устлаа." : "Чат устлаа."; t.lastElementChild.hidden = false;
  t.lastElementChild.onclick = () => { t.hidden = true; ids.forEach(id => deleted.delete(id)); write([...gone, ...read()], gone); };
  undo = setTimeout(() => t.hidden = true, 7000);
}

function say(text) {
  const t = $("toast"); t.hidden = false; t.firstElementChild.textContent = text; t.lastElementChild.hidden = true;
  clearTimeout(undo); undo = setTimeout(() => t.hidden = true, 6000);
}

// --- account --------------------------------------------------------------------
let joining = false;
function showAccount(available = true) {
  $("who").hidden = !available; $("who").lastElementChild.textContent = account || "Нэвтрэх / Бүртгүүлэх";
  $("where").textContent = account ? "Чатууд таны бүртгэлд хадгалагдаж байна. Өөр төхөөрөмжөөс нэвтрэхэд харагдана." : "Нэвтрээгүй үед чатууд зөвхөн энэ хөтөчид хадгалагдана. Нэг компьютер хэрэглэдэг хүн харж чадна.";
}
function become(name, saved) {
  account = name; chats = name ? saved : stored(); $("toast").hidden = true;
  try { name ? localStorage.setItem("mandal.signed", "1") : localStorage.removeItem("mandal.signed"); } catch { /* not essential */ }
  showAccount(); open(fresh());
}
function signedOut(message) { if (account) { become(null); say(message); } }
function accountForm(join) {
  joining = join; const guest = account ? 0 : stored().length;
  $("acc-title").textContent = account ? account : join ? "Бүртгэл үүсгэх" : "Нэвтрэх";
  $("acc-text").textContent = account ? "Бүртгэлээ устгах бол нууц үгээ оруулна уу. Бүх чат хамт устаж, сэргээх боломжгүй."
    : join ? "Чат тань зөвхөн танд харагдана. Нууц үгээ мартвал сэргээх боломжгүй тул сайн хадгалаарай." : "Нэвтэрснээр өөрийн чатуудыг утас, компьютер дээрээ харна.";
  $("acc-name").parentElement.hidden = !!account; $("acc-name").required = !account; if (account) $("acc-name").value = account;
  $("acc-pass").value = ""; $("acc-pass").autocomplete = join ? "new-password" : "current-password"; $("acc-pass").minLength = join ? 8 : 1;
  $("acc-hint").hidden = !join || !!account;
  $("acc-move").parentElement.hidden = !join || !guest; $("acc-count").textContent = guest;
  $("acc-go").textContent = account ? "Бүртгэл устгах" : join ? "Бүртгүүлэх" : "Нэвтрэх"; $("acc-go").classList.toggle("bad", !!account);
  $("acc-switch").textContent = account ? "Гарах" : join ? "Бүртгэлтэй юу? Нэвтрэх" : "Бүртгэл үүсгэх";
  $("acc-err").textContent = "";
}
$("who").onclick = () => { menu(false); accountForm(false); $("acc-name").value = ""; $("account").showModal(); (account ? $("acc-switch") : $("acc-name")).focus(); };
$("acc-close").onclick = () => $("account").close();
$("acc-switch").onclick = async () => {
  if (!account) { accountForm(!joining); $("acc-name").focus(); return; }
  try { await api("/api/logout", {}); $("account").close(); become(null); } catch (e) { $("acc-err").textContent = e.message; }
};
$("acc-form").onsubmit = async e => {
  e.preventDefault(); const go = $("acc-go"); if (go.disabled) return;
  go.disabled = true; $("acc-err").textContent = "";
  try {
    const me = { name: $("acc-name").value, password: $("acc-pass").value };
    if (account) { await api("/api/erase", me); $("account").close(); become(null); say("Бүртгэл болон бүх чат устлаа."); return; }
    const move = joining && $("acc-move").checked ? stored() : [];
    const { name } = await api(joining ? "/api/register" : "/api/login", me);
    // Chats leave this browser only after the account has them.
    const moved = await Promise.allSettled(move.map(c => api("/api/chats", plain(c), "PUT")));
    const left = move.filter((_, i) => moved[i].status === "rejected").map(c => c.id);
    if (move.length) try { localStorage.setItem(STORE, JSON.stringify(stored().filter(c => left.includes(c.id)))); } catch { /* they stay here too */ }
    const saved = await (await fetch("/api/me")).json();
    $("account").close(); become(name, saved.chats || []);
    say(left.length ? "Нэвтэрлээ. Зарим чат шилжсэнгүй, энэ хөтөчид үлдлээ." : `Сайн байна уу, ${name}!`);
  } catch (x) { $("acc-err").textContent = x.message; } finally { go.disabled = false; $("acc-pass").value = ""; }
};

// --- conversation -------------------------------------------------------------
let speech = null; // the last spoken answer, signed by the server
const lastSpeech = () => speech;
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
function refresh() {
  $("title").textContent = chat.title; $("send").disabled = pending(chat);
  document.body.classList.toggle("home", !chat.turns.length); drawList();
}

function hello() {
  const box = add("hello", `<div class="hero"><img src="/static/img/robot.webp" alt="" width="216" height="231"><div>
    <h2>Сайн байна уу! 👋<br>Мандал даатгалын <em>AI туслах</em> байна.</h2><p>Даатгалтай холбоотой асуултаа асууж, шаардлагатай мэдээллээ аваарай.</p></div></div>`);
  const button = (cls, html, question) => {
    const b = document.createElement("button"); b.type = "button"; b.className = cls; b.innerHTML = html;
    b.onclick = () => ask(question); box.append(b);
  };
  button("urgent", `<i>!</i><span><b>Осол гарсан уу?</b><span>Осол гарсан үед авах арга хэмжээ, холбогдох мэдээллийг аваарай.</span></span><u>Тусламж авах ${svg('<path d="M4 12h16M14 6l6 6-6 6"/>')}</u>`, URGENT);
  box.insertAdjacentHTML("beforeend", `<h3>${svg('<path d="M12 2c1 6 4 9 10 10-6 1-9 4-10 10-1-6-4-9-10-10 6-1 9-4 10-10"/>', true)}Танд юугаар туслах вэ?</h3>`);
  TOPICS.forEach(([title, text, question, icon]) => button("topic", `<i>${svg(icon, true)}</i><span><b>${title}</b><span>${text}</span></span><u>${NEXT}</u>`, question));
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
    const clauses = links.flatMap(x => x.passages || []);
    if (clauses.length) {
      const d = document.createElement("details"), h = document.createElement("summary"); d.className = "clause"; h.textContent = "Ашигласан гэрээний заалтыг унших"; d.append(h);
      if (clauses.some(x => /\[\D|\[\d+ цаг/.test(x))) d.append("Дөрвөлжин хаалтан доторхыг ойлгомжтой болгох гэж нэмсэн.");
      clauses.forEach(x => { const p = document.createElement("blockquote"); p.textContent = x; d.append(p); });
      t.el.append(d);
    }
  }
  down();
}

async function ask(text, voice = false, say = null) { // true when an answer arrived; `say` gets each part to read aloud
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
    if (r.status === 429) { t.error = (await r.json()).error; throw 0; }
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
        else if (e.type === "reset") { t.a = ""; draw(t); }
        else if (e.type === "speech") say?.(e.speech);
        else if (e.type === "error") t.error = e.text;
        else if (e.type === "done") { t.done = true; t.sources = e.sources; speech = e.speech; if (e.rest?.text) say?.(e.rest); }
      }
    }
    if (!t.done && !t.error) throw 0;
  } catch { t.error ||= "Серверт холбогдож чадсангүй. Дахин оролдоно уу."; }
  t.busy = false; own.at = Date.now(); draw(t);
  if (t.done && !deleted.has(own.id)) save(own);
  if (own === chat) { refresh(); if (!voice) q.focus(); }
  return !!t.done;
}

// --- controls -------------------------------------------------------------------
const narrow = matchMedia("(max-width:820px)");
if (narrow.matches) q.placeholder = "Асуултаа бичээрэй";
function menu(on) { document.body.classList.toggle("menu", on); $("shade").hidden = !on; if (on) $("new").focus(); }
function fold(on) { document.body.classList.toggle("folded", on); try { localStorage.setItem("mandal.folded", on ? "1" : ""); } catch { /* not essential */ } }
$("menu").onclick = () => narrow.matches ? menu(true) : fold(false);
$("fold").onclick = () => { narrow.matches ? menu(false) : fold(true); $("menu").focus(); };
$("shade").onclick = () => menu(false);
document.onkeydown = e => { if (e.key === "Escape" && document.body.classList.contains("menu")) { menu(false); $("menu").focus(); } };
$("more").onclick = () => $("about").showModal(); $("close").onclick = () => $("about").close();
$("new").onclick = () => open(fresh());
$("clear").onclick = () => { $("about").close(); if (pending(chat)) { deleted.add(chat.id); open(fresh()); } remove(read()); };
$("f").onsubmit = e => { e.preventDefault(); if (pending(chat)) return; const t = q.value; q.value = ""; q.style.height = ""; ask(t); };
q.onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("f").requestSubmit(); } };
q.oninput = () => { q.style.height = "auto"; q.style.height = q.scrollHeight + "px"; };
window.onstorage = e => { if (e.key === STORE && !account) { chats = read().map(c => c.id === chat.id ? chat : c); drawList(); } };
let before = null; try { if (localStorage.getItem("mandal.folded")) fold(true); before = sessionStorage.getItem("open"); } catch { /* not essential */ }
let signed = false; try { signed = !!localStorage.getItem("mandal.signed"); } catch { /* not essential */ }
if (signed) chats = []; // the chats of a guest are not shown while the account is loading
open(chats.find(c => c.id === before) || chat);
fetch("/api/me").then(r => r.json()).then(me => {
  if (!me.name) { if (signed) become(null); showAccount(me.available); return; }
  const untouched = chat; become(me.name, me.chats);
  if (untouched.turns.length) { untouched.owner = account; open(untouched); } else open(chats.find(c => c.id === before) || chat);
}).catch(() => { if (signed) become(null); showAccount(false); });
