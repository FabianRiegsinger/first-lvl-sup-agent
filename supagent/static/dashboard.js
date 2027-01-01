"use strict";
const $ = id => document.getElementById(id), TABS = {uebersicht: "Übersicht", anfragen: "Anfragen", wissen: "Wissen", evaluation: "Evaluation", system: "System"};
const state = {tab: "uebersicht", days: 7, client: "", category: "", view: "offen", q: "", offset: 0, search: ""};
let sys = null, turn = 0;

async function api(method, path, body) {
  const r = await fetch("/api/admin/" + path, {method, headers: {"Content-Type": "application/json", Authorization: "Bearer " + sessionStorage.getItem("admin")}, body: body && JSON.stringify(body)});
  if (r.status === 401 || r.status === 429) { sessionStorage.removeItem("admin"); start(); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Fehler " + r.status);
  return data;
}
const when = t => t ? new Date(t * 1000).toLocaleString("de-DE", {day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"}) : "–";
const act = (label, job, cls = "") => h("button", {class: cls, type: "button", onclick: async e => { e.target.disabled = true; try { await job(); } catch (x) { fail(x); } e.target.disabled = false; }}, label);
function fail(e) { $("error").textContent = e.message; $("error").hidden = false; }
function pick(options, value, change, label) {
  const e = h("select", {"aria-label": label, onchange: () => change(e.value)}, options.map(([v, t]) => h("option", {value: v, selected: String(v) === String(value)}, t)));
  return e;
}
function tile(label, value, now, before, format, upGood = true) {
  let delta = null;
  if (now != null && before != null && upGood !== null) {
    const d = now - before, same = format(Math.abs(d)) === format(0);
    delta = h("span", {class: same ? "" : (d > 0) === upGood ? "good" : "bad"}, same ? "unverändert" : (d > 0 ? "▲ +" : "▼ −") + format(Math.abs(d)) + " zu vorher");
  }
  return h("div", {class: "card tile"}, h("span", {}, label), h("b", {}, value), delta);
}

const views = {
  async uebersicht() {
    const m = await api("GET", `metrics?days=${state.days}&client_id=${encodeURIComponent(state.client)}&category=${encodeURIComponent(state.category)}`), n = m.now, b = m.before;
    const set = k => v => { state[k] = v; render(); };
    const day = m.daily.map(d => d.day.slice(8) + "." + d.day.slice(5, 7) + "."), col = k => m.daily.map(d => d[k]);
    const t = (label, key, f, up, extra = "") => tile(label + extra, f(n[key]), n[key], b.questions ? b[key] : null, f, up);
    return [h("div", {class: "bar"},
      pick([[1, "Heute"], [7, "Letzte 7 Tage"], [30, "Letzte 30 Tage"], [90, "Letzte 90 Tage"]], state.days, set("days"), "Zeitraum"),
      pick([["", "Alle Clients"], ...sys.clients.map(c => [c.id, c.name])], state.client, set("client"), "Client"),
      pick([["", "Alle Kategorien"], ...sys.categories.map(c => [c, c])], state.category, set("category"), "Kategorie")),
    h("div", {class: "tiles"},
      t("Fragen", "questions", num, null), t("Selbst beantwortet", "answer_rate", percent, true), t("Selbst gelöst", "deflection", percent, true),
      t("Antworten richtig", "precision", percent, true, n.reviewed ? ` (${n.reviewed} geprüft)` : ""), t("Hat geholfen", "helpful", percent, true, n.rated ? ` (${n.rated})` : ""),
      t("Antwortzeit Median", "p50", millis, false), t("Antwortzeit p95", "p95", millis, false), t("Antwortzeit p99", "p99", millis, false),
      t("Offene Tickets", "open", num, null), t("Lösungszeit (Median, Std.)", "resolution_hours", num, false), t("Von Qwen eingeordnet", "qwen_rate", percent, true), t("Notbetrieb (Wortsuche)", "fallback_rate", percent, false),
      t("Fehlerquote", "error_rate", percent, false), t("Mittlere Sicherheit", "confidence", percent, true), t("Aktive Clients", "clients", num, null)),
    h("div", {class: "grid"},
      card("Fragen pro Tag", "Selbst beantwortet oder an Menschen weitergeleitet", plot({kind: "columns", x: day, series: [{name: "Beantwortet", color: "var(--s1)", values: col("answered")}, {name: "Weitergeleitet", color: "var(--s2)", values: col("escalated")}]})),
      card("Antwortzeit pro Tag", null, plot({kind: "lines", x: day, format: millis, series: [{name: "Median", color: "var(--s1)", values: col("p50")}, {name: "p95", color: "var(--s2)", values: col("p95")}]})),
      card("Gründe für die Weitergabe", null, bars(m.reasons.map(r => ({name: r.name, value: r.count})))),
      card("Kategorien", "Anteil selbst beantworteter Fragen beim Darüberfahren", bars(m.categories.map(c => ({name: c.name, value: c.questions, extra: [["selbst beantwortet", percent(c.answer_rate)]]})))),
      card("Sicherheit der Treffer", "Links der Schwelle wird weitergeleitet", plot({kind: "columns", x: m.confidence.map((_, i) => i * 10 + "–" + (i + 1) * 10 + " %"), series: [{name: "Fragen", color: "var(--s1)", values: m.confidence}], ref: {at: sys.threshold, label: "Schwelle " + percent(sys.threshold)}})),
      card("Mittlere Sicherheit pro Tag", "Sinkt sie, ändern sich die Fragen oder das Wissen veraltet", plot({kind: "lines", x: day, max: 1, format: percent, series: [{name: "Sicherheit", color: "var(--s1)", values: col("confidence")}]})),
      card("Tageszeit", "Fragen je Stunde", plot({kind: "columns", x: m.hours.map((_, i) => i + " Uhr"), series: [{name: "Fragen", color: "var(--s1)", values: m.hours}]})),
      card("Zeit je Schritt", null, table(["Schritt", "Median", "p95"], [["Qwen: Klassifikation", "classify"], ["Qwen: Bedeutungsvektor", "embed"], ["Trainierter Agent: Suche", "search"]].map(([l, k]) => [l, millis(m.stages[k].p50), millis(m.stages[k].p95)]))))];
  },

  async anfragen() {
    const rows = await api("GET", `tickets?view=${state.view}&q=${encodeURIComponent(state.q)}&offset=${state.offset}`);
    const search = h("input", {type: "search", placeholder: "Fragen durchsuchen", value: state.q, "aria-label": "Fragen durchsuchen", onchange: () => { state.q = search.value; state.offset = 0; render(); }});
    return [h("div", {class: "bar"}, pick([["offen", "Offen"], ["ungeprueft", "Antwort noch nicht geprüft"], ["schlecht", "Falsch oder nicht hilfreich"], ["alle", "Alle"]], state.view, v => { state.view = v; state.offset = 0; render(); }, "Ansicht"), search),
      h("p", {class: "muted"}, "Jede geprüfte Antwort verbessert die Kalibrierung, jede übernommene Lösung das Wissen."),
      ...(rows.length ? rows.map(ticket) : [h("p", {}, "Keine Anfragen in dieser Ansicht.")]),
      h("p", {class: "bar"}, state.offset ? act("Neuere", () => { state.offset -= 50; render(); }) : null, rows.length === 50 ? act("Ältere", () => { state.offset += 50; render(); }) : null)];
  },

  async wissen() {
    const [all, m, job, examples] = await Promise.all([api("GET", "knowledge"), api("GET", "metrics?days=90"), api("GET", "import"), api("GET", "examples")]);
    const drafts = all.filter(e => e.draft), entries = all.filter(e => !e.draft), use = Object.fromEntries(m.usage.map(u => [u.id, u]));
    const slot = h("div"), unused = entries.filter(e => e.active && !use[e.id].uses).length;
    const body = () => entries.filter(e => (e.title + e.category + e.questions.join()).toLowerCase().includes(state.search.toLowerCase()))
      .map(e => [h("button", {onclick: () => { slot.replaceChildren(editor(e, slot)); slot.scrollIntoView(); }}, e.title), e.category, e.active ? "aktiv" : "aus", num(e.questions.length), num(use[e.id].uses), num(use[e.id].up), num(use[e.id].down), num(use[e.id].wrong), when(use[e.id].last)]);
    const list = h("div"), fill = () => list.replaceChildren(table(["Eintrag", "Kategorie", "Status", "Beispielfragen", "Genutzt", "Hilfreich", "Nicht hilfreich", "Falsch", "Zuletzt"], body())); fill();
    const search = h("input", {type: "search", value: state.search, placeholder: "Wissen durchsuchen", "aria-label": "Wissen durchsuchen", oninput: () => { state.search = search.value; fill(); }});
    return [h("div", {class: "bar"}, search, h("button", {class: "primary", onclick: () => slot.replaceChildren(editor({category: sys.categories[0], questions: []}, slot))}, "Neuer Eintrag"),
      h("button", {onclick: () => slot.replaceChildren(importer(slot))}, "Aus Confluence übernehmen"),
      act("Als YAML sichern", async () => { const a = h("a", {download: "wissen.yaml"}); a.href = URL.createObjectURL(new Blob([await api("GET", "knowledge.yaml")])); a.click(); })),
      h("p", {class: "muted"}, `${entries.length} Einträge, ${unused} davon in den letzten 90 Tagen nicht genutzt. Nach jeder Änderung trainiert der Agent neu.`),
      examples.active && entries.length > examples.active ? h("div", {class: "notice bar", style: "margin:0 0 14px"}, h("span", {}, `${examples.active} mitgelieferte Beispieleinträge sind noch aktiv. Ihre Antworten passen vermutlich nicht zu eurer Umgebung.`), act("Ausschalten", async () => { await api("DELETE", "examples"); render(); })) : null,
      importStatus(job), slot, drafts.length ? draftList(drafts, slot) : null, h("div", {class: "card"}, list)];
  },

  async evaluation() {
    const {running, runs} = await api("GET", "evaluations");
    if (running) setTimeout(() => state.tab === "evaluation" && render(), 3000);
    const head = h("div", {class: "bar"}, h("button", {class: "primary", disabled: running, onclick: async () => { try { await api("POST", "evaluations"); render(); } catch (e) { fail(e); } }}, running ? "Evaluation läuft …" : "Evaluation starten"),
      h("span", {class: "muted"}, "Prüft den Agenten mit Testfragen, deren richtige Antwort bekannt ist."));
    if (!runs.length) return [head, h("p", {}, "Noch keine Evaluation gelaufen.")];
    const r = runs[0], m = r.metrics, b = runs[1]?.metrics || {}, t = (l, k, f, up) => tile(l, f(m[k]), m[k], b[k], f, up);
    const rec = m.recommended_threshold, wrong = r.details.filter(d => d.split === "test" && (!d.ok || d.category !== d.found_category));
    const peak = Math.max(...m.confusion.matrix.flat()) || 1, x = m.sweep.map(q => percent(q.threshold));
    return [head, rec != null && rec !== sys.threshold ? h("div", {class: "notice bar"}, h("span", {}, `Empfohlene Schwelle: ${percent(rec)} statt ${percent(sys.threshold)}. Sie ist die Schwelle mit den meisten Antworten bei mindestens ${percent(sys.target_precision)} richtigen.`),
        act("Übernehmen", async () => { await api("PUT", "threshold", {value: rec}); render(); })) : null,
      h("div", {class: "tiles"}, t("Insgesamt richtig gehandelt", "success", percent, true), t("Gegebene Antworten richtig", "precision", percent, true), t("Lösbare Fragen beantwortet", "coverage", percent, true),
        t("Unlösbare fälschlich beantwortet", "false_answer_rate", percent, false), t("Kategorie richtig", "category_accuracy", percent, true), t("Kategorie F1 (Makro)", "category_f1", percent, true),
        t("Richtiger Eintrag auf Platz 1", "hit1", percent, true), t("Richtiger Eintrag in den ersten 3", "hit3", percent, true), t("Mittlerer Kehrrang (MRR)", "mrr", percent, true), t("Kalibrierungsfehler", "calibration_error", percent, false), t("Antwortzeit p95", "ms_p95", millis, false)),
      h("p", {class: "muted"}, `${m.cases} Testfragen, Schwelle ${percent(m.threshold)}, ${r.config.classify} und ${r.config.embed}, ${r.config.entries} Einträge, ${when(r.created_at)}.` + (runs[1] ? " Veränderungen gegenüber dem Lauf davor." : "")),
      h("div", {class: "grid"}, card("Wirkung der Schwelle", "Höher heißt vorsichtiger: weniger Antworten, weniger Fehler", plot({kind: "lines", x, max: 1, format: percent, ref: {at: Math.min(1, sys.threshold / .95), label: "Aktuell " + percent(sys.threshold)},
          series: [{name: "Antworten richtig", color: "var(--s1)", values: m.sweep.map(q => q.precision)}, {name: "Lösbare beantwortet", color: "var(--s2)", values: m.sweep.map(q => q.coverage)}, {name: "Unlösbare beantwortet", color: "var(--s3)", values: m.sweep.map(q => q.false_answer_rate)}]})),
        card("Verwechslungen", "Zeile: richtige Kategorie, Spalte: erkannte", h("div", {class: "scroll"}, h("table", {class: "heat"}, h("tr", {}, h("th"), m.confusion.labels.map(l => h("th", {title: l}, l.slice(0, 5)))),
          m.confusion.matrix.map((row, i) => h("tr", {}, h("th", {}, m.confusion.labels[i]), row.map((v, j) => h("td", {title: `${m.confusion.labels[i]} als ${m.confusion.labels[j]}: ${v}`, style: v ? `background:color-mix(in srgb,var(--s1) ${15 + 45 * v / peak}%,var(--surface))` : ""}, v || ""))))))),
        ),
      h("div", {class: "card", style: "margin-top:14px"}, h("h2", {}, `Auffällige Testfragen (${wrong.length})`), table(["Frage", "Kategorie", "Erwartet", "Bester Treffer", "Sicherheit", "Ergebnis"], wrong.map(d => [d.question, d.category === d.found_category ? d.category : `${d.category}, erkannt: ${d.found_category}`, d.kb || "weiterleiten", d.top[0], percent(d.confidence), d.ok ? "richtig, nur Kategorie falsch" : d.answered ? "falsch beantwortet" : "unnötig weitergeleitet"]))),
      h("div", {class: "card", style: "margin-top:14px"}, h("h2", {}, "Bisherige Läufe"), table(["Zeit", "Modelle", "Schwelle", "Richtig gehandelt", "Antworten richtig", "Lösbare beantwortet", "Kategorie", "p95"], runs.map(q => [when(q.created_at), q.config.classify + " / " + q.config.embed, percent(q.metrics.threshold), percent(q.metrics.success), percent(q.metrics.precision), percent(q.metrics.coverage), percent(q.metrics.category_accuracy), millis(q.metrics.ms_p95)])))];
  },

  async system() {
    const hours = Math.floor(sys.uptime_s / 3600), one = (l, v, note, bad) => h("div", {class: "card tile"}, h("span", {}, l), h("b", {class: bad ? "bad" : ""}, v), h("span", {}, note));
    const th = h("input", {type: "number", min: 0, max: 100, step: 1, value: Math.round(sys.threshold * 100), "aria-label": "Schwelle in Prozent", style: "width:90px"}), x = sys.samples.map(q => new Date(q.t * 1000).toLocaleTimeString("de-DE", {hour: "2-digit", minute: "2-digit"}));
    return [h("div", {class: "tiles"}, one("Sprachmodell", sys.llm.state, sys.llm.missing.length ? "ollama pull " + sys.llm.missing.join(" ") : sys.models.classify, !["bereit", "aus"].includes(sys.llm.state)),
        one("Suche", sys.modes.includes("semantisch") ? "nach Bedeutung" : "nach Wörtern", "trainiert " + when(sys.trained_at)), one("Mailversand", sys.mail.configured ? "eingerichtet" : "nicht eingerichtet", `${sys.mail.sent} gesendet, ${sys.mail.pending} wartend, ${sys.mail.failed} gescheitert`, !sys.mail.configured || sys.mail.failed),
        one("Zustellzeit Mail", sys.mail.delay_p50_s == null ? "–" : num(sys.mail.delay_p50_s) + " s", "Median der letzten 7 Tage"), one("CPU", num(sys.cpu) + " %", "jetzt"), one("Arbeitsspeicher", num(sys.ram) + " %", "belegt"), one("Datenträger", num(sys.disk) + " %", "belegt", sys.disk > 90), one("Läuft seit", hours ? hours + " Std." : Math.floor(sys.uptime_s / 60) + " Min.", "seit dem letzten Start")),
      h("div", {class: "grid"}, card("Auslastung", "Letzte 24 Stunden", plot({kind: "lines", x, max: 100, format: v => num(v) + (v == null ? "" : " %"), series: [{name: "CPU", color: "var(--s1)", values: sys.samples.map(q => q.cpu)}, {name: "Arbeitsspeicher", color: "var(--s2)", values: sys.samples.map(q => q.ram)}]})),
        card("Schwelle", "Ab dieser Sicherheit antwortet der Agent selbst", h("p", {class: "bar"}, th, "%", act("Speichern", async () => { await api("PUT", "threshold", {value: th.value / 100}); render(); })))),
      h("div", {class: "card", style: "margin-top:14px"}, h("h2", {}, "Clients"), sys.clients.length ? table(["Name", "Gerät", "IP", "Fragen", "Zuletzt", "Status", ""], sys.clients.map(c => [c.name, c.platform, c.last_ip, num(c.questions), when(c.last_seen), c.active ? "aktiv" : "gesperrt", act(c.active ? "Sperren" : "Freigeben", async () => { await api("PUT", "clients/" + c.id, {active: !c.active}); render(); })])) : h("p", {class: "muted"}, "Noch kein Client angemeldet.")),
      h("div", {class: "card", style: "margin-top:14px"}, h("h2", {}, "Nicht zugestellte Mails"), sys.outbox.length ? table(["Zeit", "An", "Betreff", "Versuche", "Fehler", ""], sys.outbox.map(o => [when(o.created_at), o.recipient || "kein Empfänger eingerichtet", o.subject, num(o.attempts), o.error || "–", act("Erneut senden", async () => { await api("POST", `outbox/${o.id}/retry`); render(); })])) : h("p", {class: "muted"}, "Keine.")),
      h("div", {class: "card", style: "margin-top:14px"}, h("h2", {}, "Letzte Störungen"), sys.events.length ? table(["Zeit", "Bereich", "Meldung"], sys.events.map(e => [when(e.ts), e.kind, e.message])) : h("p", {class: "muted"}, "Keine."))];
  }
};

function ticket(t) {
  const slot = h("div"), c = t.candidates.map(x => `${x.title} (${num(x.score * 100)})`).join(", ");
  const solve = () => {
    const a = h("textarea", {"aria-label": "Lösung"}); a.value = t.resolution || "";
    const send = async () => { if (!a.value.trim()) throw new Error("Bitte eine Lösung eingeben"); await api("POST", `tickets/${t.id}/resolve`, {answer: a.value}); };
    slot.replaceChildren(h("label", {}, "Lösung (der Client sieht sie)"), a, h("p", {class: "bar"}, act("Lösung senden", async () => { await send(); render(); }, "primary"),
      act("Senden und ins Wissen übernehmen", async () => { await send(); slot.replaceChildren(editor({category: t.category, title: t.question.slice(0, 100), answer: a.value, questions: [t.question]}, slot)); })));
  };
  const learn = async () => {
    const list = await api("GET", "knowledge"), choose = pick(list.filter(e => e.active).map(e => [e.id, e.title]), t.candidates[0]?.kb_id, () => {}, "Eintrag");
    slot.replaceChildren(h("label", {}, "Diese Frage gehört zu"), h("p", {class: "bar"}, choose, act("Als Beispielfrage ergänzen", async () => { const e = list.find(x => x.id === choose.value); await api("PUT", "knowledge", {...e, active: !!e.active, questions: [...e.questions, t.question]}); render(); }, "primary")));
  };
  return h("article", {class: "card ticket"}, h("div", {class: "muted"}, `${when(t.created_at)} · ${t.client} · ${t.category} · ${{answered: "beantwortet", escalated: "offen", resolved: "gelöst"}[t.status]} · Sicherheit ${percent(t.confidence)} (nötig ${percent(t.threshold)}) · ${millis(t.ms_total)}`),
    h("p", {}, h("strong", {}, t.question)), t.answer ? h("p", {}, t.answer) : null, t.resolution ? h("p", {}, "Lösung: " + t.resolution) : null,
    h("details", {}, h("summary", {}, "Einzelheiten"), h("p", {class: "muted"}, `Ticket ${t.id}\nKontakt: ${t.contact || "–"}\nErkannt durch: ${t.category_source}, Suche: ${t.mode}\nÄhnlichste Einträge: ${c || "–"}\n` + Object.entries(t.meta).map(([k, v]) => k + ": " + v).join("\n"))),
    h("p", {class: "bar"}, t.answered ? [act(t.review === 1 ? "✓ Richtig" : "Richtig", async () => { await api("POST", `tickets/${t.id}/review`, {correct: true}); render(); }), act(t.review === 0 ? "✓ Falsch" : "Falsch", async () => { await api("POST", `tickets/${t.id}/review`, {correct: false}); render(); })] : [],
      t.status === "escalated" ? act("Lösen", solve) : null, act("Vorhandenem Wissen zuordnen", learn), t.feedback != null ? h("span", {class: "muted"}, t.feedback ? "Nutzer: hat geholfen" : "Nutzer: hat nicht geholfen") : null), slot);
}
function editor(e, slot) {
  const title = h("input", {value: e.title || "", style: "width:100%", "aria-label": "Titel"}), cat = pick(sys.categories.map(c => [c, c]), e.category, () => {}, "Kategorie"), q = h("textarea", {"aria-label": "Beispielfragen"}), a = h("textarea", {"aria-label": "Antwort"}), on = h("input", {type: "checkbox", checked: e.active !== 0, "aria-label": "Aktiv"});
  q.value = e.questions.join("\n"); a.value = e.answer || "";
  return h("div", {class: "card", style: "margin:12px 0"}, h("label", {}, "Titel"), title, h("label", {}, "Kategorie"), cat, h("label", {}, "Beispielfragen, eine je Zeile. Drei bis fünf verschiedene Formulierungen sind gut."), q, h("label", {}, "Geprüfte Antwort"), a, h("p", {}, on, " Aktiv"),
    h("p", {class: "bar"}, act(e.draft ? "Speichern und übernehmen" : "Speichern", async () => { await api("PUT", "knowledge", {id: e.id || "", title: title.value, category: cat.value, questions: q.value.split("\n").filter(x => x.trim()), answer: a.value, active: on.checked}); render(); }, "primary"), act("Abbrechen", () => slot.replaceChildren())));
}

function importer(slot) {
  const field = (label, props) => { const i = h("input", {"aria-label": label, style: "width:100%", ...props}); return [i, [h("label", {}, label), i]]; };
  const [url, a] = field("Link zu einer Seite oder einem Bereich", {type: "url", placeholder: "https://firma.atlassian.net/wiki/spaces/IT/..."}), [user, b] = field("E-Mail-Adresse bei Confluence Cloud, sonst leer lassen", {autocomplete: "off"}),
    [token, c] = field("Zugangstoken, bei öffentlichen Seiten leer lassen", {type: "password", autocomplete: "new-password"}), sub = h("input", {type: "checkbox", checked: true, "aria-label": "Unterseiten mit einlesen"});
  return h("div", {class: "card", style: "margin:12px 0"}, h("h2", {}, "Aus Confluence übernehmen"), h("span", {class: "muted"}, "Der Server liest die Seiten einmal ein. Das Token wird nicht gespeichert, und danach braucht er Confluence nicht mehr."), a, b, c, h("p", {}, sub, " Unterseiten mit einlesen"),
    h("p", {class: "bar"}, act("Einlesen", async () => { await api("POST", "import", {url: url.value, user: user.value, token: token.value, children: sub.checked}); render(); }, "primary"), act("Abbrechen", () => slot.replaceChildren())));
}
function importStatus(job) {
  if (job.running) {
    setTimeout(async () => { const still = $("import"); if (!still) return; try { const next = await api("GET", "import"); next.running ? still.replaceWith(importStatus(next)) : render(); } catch (e) { fail(e); } }, 2000);
    return h("div", {class: "notice", id: "import", role: "status", style: "margin:0 0 14px"}, job.total == null ? "Confluence: suche Seiten …" : `Confluence: Seite ${Math.min(job.done + 1, job.total)} von ${job.total}, ${job.added} Entwürfe. Du kannst weiterarbeiten.`);
  }
  if (job.error) return h("div", {class: "notice", role: "alert", style: "margin:0 0 14px"}, "Der Import ist gescheitert: " + job.error + (job.added ? ` ${job.added} Entwürfe wurden vorher gespeichert.` : ""));
  if (job.pages == null) return null;
  return h("div", {class: "notice", style: "margin:0 0 14px"}, `Import fertig: Seiten gelesen: ${job.pages}, Entwürfe angelegt: ${job.added}, schon vorhanden: ${job.known}, Seiten ohne Text: ${job.empty}.`, job.problems.length ? h("details", {}, h("summary", {}, `${job.problems.length} Hinweise`), h("ul", {}, job.problems.map(p => h("li", {}, p)))) : null);
}
function draftList(drafts, slot) {
  const decide = (ids, accept) => async () => { await api("POST", "drafts", {ids, accept}); render(); };
  const images = drafts.filter(e => e.answer.includes("[Bild]")).length;
  return h("section", {class: "card", style: "margin-bottom:14px"}, h("h2", {}, `Entwürfe zum Prüfen (${drafts.length})`),
    h("div", {class: "muted"}, "Der Agent nutzt sie erst nach der Übernahme. Kategorie und Beispielfragen hat Qwen vorgeschlagen." + (images ? ` Entwürfe mit Bildern, die in der Antwort fehlen: ${images}.` : "")),
    h("p", {class: "bar"}, act("Alle übernehmen", decide(drafts.map(e => e.id), true), "primary"), act("Alle verwerfen", () => { slot.replaceChildren(h("div", {class: "notice bar", style: "margin:12px 0"}, `Wirklich alle ${drafts.length} Entwürfe löschen?`, act("Löschen", decide(drafts.map(e => e.id), false)), act("Abbrechen", () => slot.replaceChildren()))); slot.scrollIntoView(); })),
    drafts.map(e => h("details", {}, h("summary", {}, `${e.title} · ${e.category}`), h("p", {style: "white-space:pre-wrap;overflow-wrap:anywhere"}, e.answer), h("p", {class: "muted", style: "white-space:pre-wrap"}, "Beispielfragen:\n" + e.questions.join("\n")),
      h("p", {class: "bar"}, act("Übernehmen", decide([e.id], true), "primary"), act("Bearbeiten", () => { slot.replaceChildren(editor(e, slot)); slot.scrollIntoView(); }), act("Verwerfen", decide([e.id], false)), /^https?:/.test(e.source || "") ? h("a", {href: e.source, target: "_blank", rel: "noreferrer"}, "Original öffnen") : null))));
}

async function render() {
  const mine = ++turn; $("error").hidden = true; $("tip").hidden = true;
  $("tabs").replaceChildren(...Object.entries(TABS).map(([k, l]) => h("button", {role: "tab", "aria-selected": String(k === state.tab), onclick: () => { state.tab = k; render(); }}, l)));
  $("view").style.opacity = .6;
  try {
    sys = await api("GET", "system"); $("title").textContent = sys.name;
    const parts = await views[state.tab]();
    if (mine !== turn) return;
    if (!sys.mail.configured && state.tab === "uebersicht") parts.unshift(h("div", {class: "notice", style: "margin:0 0 14px"}, "Der Mailversand ist nicht eingerichtet. Weitergeleitete Fragen warten im Postausgang und unter „Anfragen“."));
    $("view").replaceChildren(...parts.filter(Boolean));
  } catch (e) { if (sessionStorage.getItem("admin")) fail(e); }
  $("view").style.opacity = 1;
}
function start() {
  const ok = !!sessionStorage.getItem("admin");
  $("login").hidden = ok; $("app").hidden = $("logout").hidden = !ok;
  if (ok) render();
}
$("login").onsubmit = async e => {
  e.preventDefault(); $("loginerr").textContent = ""; sessionStorage.setItem("admin", $("token").value.trim());
  try { await api("GET", "system"); $("token").value = ""; start(); } catch (x) { $("loginerr").textContent = x.message; }
};
$("logout").onclick = () => { sessionStorage.removeItem("admin"); start(); };
setInterval(() => { if (!document.hidden && sessionStorage.getItem("admin") && ["uebersicht", "system"].includes(state.tab) && !$("view").contains(document.activeElement)) render(); }, 30000);
start();
