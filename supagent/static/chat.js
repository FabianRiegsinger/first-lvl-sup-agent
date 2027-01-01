"use strict";
const $ = id => document.getElementById(id), store = localStorage;
let open = JSON.parse(store.getItem("open") || "[]"); // weitergeleitete Tickets, auf deren Antwort noch gewartet wird

async function api(method, path, body) {
  const r = await fetch(path, {method, headers: {"Content-Type": "application/json", Authorization: "Bearer " + store.getItem("key")}, body: body && JSON.stringify(body)});
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) { store.removeItem("key"); view(); }
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Das hat nicht geklappt (" + r.status + ")");
  return data;
}
function say(text, mine) {
  const d = document.createElement("div");
  d.className = "msg" + (mine ? " me" : ""); d.textContent = text;
  $("log").append(d); d.scrollIntoView({block: "end"});
  return d;
}
function remember() { store.setItem("open", JSON.stringify(open)); }
function forwarded(t) {
  say("Dazu habe ich keine sichere Antwort. Deine Frage ist beim Support-Team. Die Antwort erscheint hier, sobald sie da ist.\nTicket " + t.ticket.slice(0, 8));
  if (!open.includes(t.ticket)) { open.push(t.ticket); remember(); }
}
function answer(t) {
  if (t.status === "escalated") return forwarded(t);
  const box = say(t.answer), row = document.createElement("div");
  for (const [label, helpful] of [["Hat geholfen", true], ["Hat nicht geholfen", false]]) {
    const b = document.createElement("button"); b.textContent = label;
    b.onclick = async () => {
      try {
        const r = await api("POST", "/api/questions/" + t.ticket + "/feedback", {helpful});
        row.remove();
        helpful ? say("Danke für die Rückmeldung.") : forwarded(r);
      } catch (e) { say(e.message); }
    };
    row.append(b);
  }
  box.append(row); box.scrollIntoView({block: "end"});
}
async function poll() {
  if (!store.getItem("key")) return;
  for (const id of [...open]) {
    try {
      const t = await api("GET", "/api/questions/" + id);
      if (t.status !== "resolved") continue;
      say("Antwort vom Support-Team auf „" + t.question + "“:\n\n" + t.answer);
      open = open.filter(x => x !== id); remember();
    } catch { return; }
  }
}
function view() {
  const joined = !!store.getItem("key");
  $("join").hidden = joined; $("ask").hidden = !joined;
  if (joined) $("q").focus();
}
$("join").onsubmit = async e => {
  e.preventDefault(); $("joinerr").textContent = "";
  try {
    const r = await api("POST", "/api/clients", {code: $("code").value, name: $("name").value, platform: "Browser " + (navigator.platform || "")});
    store.setItem("key", r.key); store.setItem("contact", $("contact").value); view();
    say("Hallo! Beschreibe kurz dein Problem.");
  } catch (err) { $("joinerr").textContent = err.message; }
};
$("ask").onsubmit = async e => {
  e.preventDefault();
  const q = $("q").value.trim(), button = $("ask").querySelector("button");
  if (q.length < 3) return;
  $("q").value = ""; say(q, true); button.disabled = true;
  const wait = say("Ich suche …");
  try { const t = await api("POST", "/api/questions", {question: q, contact: store.getItem("contact") || ""}); wait.remove(); answer(t); }
  catch (err) { wait.remove(); say(err.message); $("q").value = q; }
  button.disabled = false; $("q").focus();
};
view(); poll(); setInterval(poll, 30000);
