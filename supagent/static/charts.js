"use strict";
// Kleine SVG-Diagramme ohne fremde Bibliothek, damit das Dashboard ohne Internet läuft.
const SVG = "http://www.w3.org/2000/svg";
function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) e[k] = v; else if (k === "class") e.className = v; else if (v === true) e.setAttribute(k, ""); else if (v !== false && v != null) e.setAttribute(k, v);
  }
  e.append(...kids.flat().filter(k => k != null)); return e;
}
function s(tag, attrs = {}, ...kids) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.append(...kids); return e;
}
const num = v => v == null ? "–" : v.toLocaleString("de-DE", {maximumFractionDigits: 1});
const percent = v => v == null ? "–" : (v * 100).toLocaleString("de-DE", {maximumFractionDigits: 0}) + " %";
const millis = v => v == null ? "–" : v >= 1000 ? num(v / 1000) + " s" : num(Math.round(v)) + " ms";

function tip(target, title, rows) {
  const show = ev => {
    const t = document.getElementById("tip"), r = target.getBoundingClientRect();
    t.replaceChildren(h("div", {class: "muted"}, title), ...rows.map(([name, value, color]) =>
      h("div", {}, color ? h("i", {style: "background:" + color}) : null, h("b", {}, value), h("span", {class: "muted"}, name))));
    t.hidden = false;
    const x = ev.clientX || r.left + r.width / 2, y = ev.clientY || r.top;
    t.style.left = Math.max(8, Math.min(x + 14, innerWidth - t.offsetWidth - 8)) + "px";
    t.style.top = Math.max(8, y - t.offsetHeight - 12) + "px";
  };
  const hide = () => { document.getElementById("tip").hidden = true; };
  target.setAttribute("tabindex", "0"); target.setAttribute("role", "img");
  target.setAttribute("aria-label", title + ": " + rows.map(r => r[0] + " " + r[1]).join(", "));
  target.onpointermove = target.onfocus = show; target.onpointerleave = target.onblur = hide;
}
function ticks(max) {
  if (max <= 0) return [0, 1];
  const raw = max / 4, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(m => m * mag).find(m => m >= raw);
  const out = []; for (let v = 0; v < max + step * .999; v += step) out.push(+v.toFixed(6));
  return out;
}
function card(title, note, ...body) { return h("section", {class: "card"}, h("h2", {}, title), note ? h("div", {class: "muted"}, note) : null, ...body); }
function table(heads, rows, cls = "") {
  const numeric = heads.map((_, i) => rows.length > 0 && rows.every(r => typeof r[i] !== "object" && /^[–\d.,\s%ms]+$/.test(String(r[i]))));
  return h("div", {class: "scroll"}, h("table", {class: cls}, h("thead", {}, h("tr", {}, heads.map((x, i) => h("th", {class: numeric[i] ? "n" : ""}, x)))),
    h("tbody", {}, rows.map(r => h("tr", {}, r.map((c, i) => h("td", {class: numeric[i] ? "n" : ""}, c ?? "–")))))));
}
function legend(series, line) { return series.length < 2 ? null : h("div", {class: "legend"}, series.map(x => h("span", {}, h("i", {class: line ? "line" : "", style: "background:" + x.color}), x.name))); }

// kind "columns" (gestapelt) oder "lines"; ref = {at: 0..1 Anteil der x-Achse, label}
function plot({kind, x, series, format = num, max, ref, empty = "Noch keine Daten in diesem Zeitraum"}) {
  const all = series.flatMap(q => q.values).filter(v => v != null);
  if (!all.length || (kind === "columns" && !all.some(v => v > 0))) return h("p", {class: "muted"}, empty);
  const W = 560, H = 220, L = 52, R = 12, T = ref ? 26 : 12, B = 26, pw = W - L - R, ph = H - T - B, n = x.length;
  const top = kind === "columns" ? Math.max(...x.map((_, i) => series.reduce((a, q) => a + (q.values[i] || 0), 0))) : Math.max(...all);
  const ys = max ? [0, .25, .5, .75, 1].map(v => v * max) : ticks(top).filter(v => kind !== "columns" || Number.isInteger(v));
  const hi = ys[ys.length - 1], Y = v => T + ph - v / hi * ph, band = pw / n;
  const X = i => kind === "columns" ? L + band * (i + .5) : n === 1 ? L + pw / 2 : L + pw * i / (n - 1);
  const g = s("svg", {viewBox: `0 0 ${W} ${H}`});
  for (const v of ys) g.append(s("line", {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: v ? "var(--grid)" : "var(--axis)"}), s("text", {x: L - 8, y: Y(v) + 4, "text-anchor": "end"}, format(v)));
  const every = Math.ceil(n / 7);
  x.forEach((t, i) => { if (i % every === 0) g.append(s("text", {x: X(i), y: H - 6, "text-anchor": "middle"}, t)); });
  if (ref) {
    const rx = L + pw * ref.at;
    g.append(s("line", {x1: rx, x2: rx, y1: T, y2: T + ph, stroke: "var(--ink2)", "stroke-width": 1.5, "stroke-dasharray": "6 4"}),
      s("text", {x: rx, y: 14, "text-anchor": ref.at > .7 ? "end" : "middle"}, ref.label));
  }
  if (kind === "lines") for (const q of series) {
    let d = "", pen = false;
    q.values.forEach((v, i) => { if (v == null) { pen = false; return; } d += (pen ? "L" : "M") + X(i) + " " + Y(v); pen = true; });
    g.append(s("path", {d, fill: "none", stroke: q.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round"}));
    q.values.forEach((v, i) => { if (v != null && q.values[i - 1] == null && q.values[i + 1] == null) g.append(s("circle", {cx: X(i), cy: Y(v), r: 4, fill: q.color, stroke: "var(--surface)", "stroke-width": 2})); });
  }
  x.forEach((t, i) => {
    const w = kind === "columns" ? band : n > 1 ? pw / (n - 1) : pw, hit = s("g", {});
    if (kind === "columns") {
      const bw = Math.min(24, band * .7); let base = 0;
      const shown = series.filter(q => q.values[i] > 0);
      shown.forEach((q, k) => {
        const y0 = Y(base) - (k ? 2 : 0), y1 = Y(base + q.values[i]), height = Math.max(1, y0 - y1), r = k === shown.length - 1 ? Math.min(4, height, bw / 2) : 0, x0 = X(i) - bw / 2;
        hit.append(s("path", {class: "mark", fill: q.color, d: `M${x0} ${y0}V${y0 - height + r}q0 ${-r} ${r} ${-r}h${bw - 2 * r}q${r} 0 ${r} ${r}V${y0}Z`}));
        base += q.values[i];
      });
    } else {
      const line = s("line", {x1: X(i), x2: X(i), y1: T, y2: T + ph, stroke: "var(--axis)", visibility: "hidden"});
      hit.append(line); hit.addEventListener("pointerenter", () => line.setAttribute("visibility", "visible")); hit.addEventListener("pointerleave", () => line.setAttribute("visibility", "hidden"));
    }
    const from = Math.max(L, X(i) - w / 2), to = Math.min(W - R, X(i) + w / 2);
    hit.append(s("rect", {x: from, y: T, width: Math.max(1, to - from), height: ph, fill: "transparent"}));
    tip(hit, t, series.map(q => [q.name, format(q.values[i]), q.color]));
    g.append(hit);
  });
  return h("div", {}, legend(series, kind === "lines"), g,
    h("details", {}, h("summary", {}, "Als Tabelle"), table(["", ...series.map(q => q.name)], x.map((t, i) => [t, ...series.map(q => format(q.values[i]))]))));
}
// Waagerechte Balken: rows = [{name, value, extra: [[Name, Text]]}]
function bars(rows, format = num) {
  if (!rows.length) return h("p", {class: "muted"}, "Noch keine Daten in diesem Zeitraum");
  const W = 560, L = 220, RH = 30, top = Math.max(...rows.map(r => r.value)) || 1, g = s("svg", {viewBox: `0 0 ${W} ${rows.length * RH}`});
  rows.forEach((r, i) => {
    const w = Math.max(2, (W - L - 60) * r.value / top), y = i * RH + 6, q = Math.min(4, w / 2), hit = s("g", {});
    const name = r.name.length > 32 ? r.name.slice(0, 31) + "…" : r.name;
    hit.append(s("rect", {x: 0, y: i * RH, width: W, height: RH, fill: "transparent"}), s("text", {x: L - 10, y: y + 13, "text-anchor": "end", class: "v"}, name),
      s("path", {class: "mark", fill: "var(--s1)", d: `M${L} ${y}h${w - q}q${q} 0 ${q} ${q}v${18 - 2 * q}q0 ${q} ${-q} ${q}H${L}Z`}), s("text", {x: L + w + 8, y: y + 13, class: "v"}, format(r.value)));
    tip(hit, r.name, [["Anzahl", format(r.value), "var(--s1)"], ...(r.extra || [])]); g.append(hit);
  });
  return g;
}
