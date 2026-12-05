"""Sortier- und filterbare HTML-Tabelle der Suchergebnisse, abrufbar unter /t/<token>. FILTER_OVERLAY v2.

Die Spalten ergeben sich aus den Daten (siehe enrich.build_table): Kern- und abgeleitete Spalten plus die
Kategorie-Merkmale der Anzeigen (bei Notebooks z. B. RAM, Speicher, Farbe; bei Fahrrädern Art, Typ).
"""
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, List, Optional

from .enrich import Listing, build_table

TTL_SECONDS = 7 * 24 * 3600
MAX_TABLES = 50

_lock = threading.Lock()
_store: "OrderedDict[str, tuple]" = OrderedDict()


def store_table(html: str) -> str:
    token = secrets.token_urlsafe(16)
    now = time.time()
    with _lock:
        for k in [k for k, (exp, _) in _store.items() if exp < now]:
            del _store[k]
        _store[token] = (now + TTL_SECONDS, html)
        while len(_store) > MAX_TABLES:
            _store.popitem(last=False)
    return token


def get_table(token: str) -> Optional[str]:
    with _lock:
        entry = _store.get(token)
        if not entry or entry[0] < time.time():
            _store.pop(token, None)
            return None
        return entry[1]


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def render_html(items: List[Listing], title: str, subtitle: str, hidden_old: int = 0) -> str:
    columns, cells = build_table(items)
    cols = [
        {"k": c.key, "label": c.label, "kind": c.kind, "num": c.num, "filter": c.filter,
         "vis": c.visible, "cov": round(c.coverage, 2), "core": c.core}
        for c in columns
    ]
    rows = []
    for it, row in zip(items, cells):
        rows.append({
            "url": it.url,
            "t": {k: v[0] for k, v in row.items()},
            "n": {k: v[1] for k, v in row.items() if v[1] is not None},
        })
    # <, > und & im JSON als \\uXXXX: ein Titel kann weder </script> noch <!-- einschleusen
    data = json.dumps({"cols": cols, "rows": rows}, ensure_ascii=False)
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    values = {
        "__TITLE__": _esc(title), "__SUB__": _esc(subtitle),
        "__STAMP__": _esc(datetime.now().strftime("%d.%m.%Y %H:%M")),
        "__HIDDEN__": str(int(hidden_old)), "__DATA__": data,
    }
    # ein Durchgang: Platzhalter in eingesetzten Werten werden nicht erneut ersetzt
    return re.sub("|".join(re.escape(k) for k in values), lambda m: values[m.group(0)], _TEMPLATE)


_TEMPLATE = """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>__TITLE__</title>
<style>
  :root { --bg:#f6f7f9; --card:#fff; --ink:#1c2230; --mute:#667085; --line:#e3e6ec; --acc:#1f5eff; --ok:#0f7b46; --warn:#b45309; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--ink); font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }
  main { max-width:1500px; margin:0 auto; padding:24px 16px 48px; }
  h1 { font-size:20px; margin:0 0 4px; }
  .sub { color:var(--mute); margin:0 0 16px; }
  .bar { display:flex; flex-wrap:wrap; gap:10px 20px; align-items:center; background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 16px; margin-bottom:12px; }
  .bar label { display:flex; gap:6px; align-items:center; }
  input[type=search], input[type=number] { padding:6px 10px; border:1px solid var(--line); border-radius:6px; font:inherit; background:#fff; }
  input[type=search] { min-width:200px; }
  input[type=number] { width:92px; }
  button { font:inherit; padding:6px 12px; border:1px solid var(--line); border-radius:6px; background:#fff; cursor:pointer; }
  button:hover { background:#f0f3f9; }
  .count { margin-left:auto; color:var(--mute); }
  .wrap { background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:auto; max-height:78vh; }
  table { border-collapse:collapse; width:100%; }
  th, td { padding:8px 10px; text-align:left; border-bottom:1px solid var(--line); vertical-align:top; }
  th { position:sticky; top:0; z-index:2; background:#eef1f6; white-space:nowrap; font-weight:600; font-size:12px; text-transform:uppercase; letter-spacing:.03em; }
  th .lab { cursor:pointer; user-select:none; }
  th .lab:hover { color:var(--acc); }
  th .ar::after { content:"↕"; opacity:.3; margin-left:4px; }
  th.s-asc .ar::after { content:"▲"; opacity:1; }
  th.s-desc .ar::after { content:"▼"; opacity:1; }
  th .fb { margin-left:6px; padding:0 6px; border:1px solid transparent; border-radius:4px; background:transparent; font-size:11px; color:var(--mute); }
  th .fb:hover { background:#dfe5f1; }
  th.filtered .fb { background:var(--acc); color:#fff; }
  tr:last-child td { border-bottom:none; }
  tr:hover td { background:#fafbfd; }
  td.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .tag { display:inline-block; padding:2px 10px; border-radius:99px; font-size:12px; white-space:nowrap; }
  .t-ok { background:#e3f6ec; color:var(--ok); }
  .t-model { background:#e7efff; color:#1b44b5; }
  .t-warn { background:#fdf1dc; color:var(--warn); }
  .mute { color:var(--mute); font-size:12px; }
  a { color:var(--acc); text-decoration:none; } a:hover { text-decoration:underline; }
  .pop { position:absolute; z-index:10; background:#fff; border:1px solid var(--line); border-radius:10px; box-shadow:0 8px 28px rgba(20,30,60,.18); padding:12px; width:260px; text-transform:none; letter-spacing:0; font-weight:400; font-size:14px; }
  .pop .opts { max-height:240px; overflow:auto; margin:8px 0; border:1px solid var(--line); border-radius:6px; padding:4px 0; }
  .pop .opt { display:flex; gap:8px; align-items:center; padding:3px 10px; cursor:pointer; }
  .pop .opt:hover { background:#f3f6fb; }
  .pop .opt span.n { margin-left:auto; color:var(--mute); font-size:12px; }
  .pop .row { display:flex; gap:8px; justify-content:space-between; }
  .pop input[type=search] { width:100%; min-width:0; }
  .cols { display:grid; grid-template-columns:repeat(auto-fill,minmax(210px,1fr)); gap:4px 16px; padding:6px 0; }
  .legend { margin-top:16px; color:var(--mute); font-size:13px; }
  .legend li { margin:2px 0; }
</style>
</head>
<body>
<main>
  <h1>__TITLE__</h1>
  <p class="sub">__SUB__ · erstellt __STAMP__</p>

  <div class="bar">
    <label>Preis von <input type="number" id="pMin" min="0" step="10" placeholder="min"> bis <input type="number" id="pMax" min="0" step="10" placeholder="max"> €</label>
    <label>Alter bis <input type="number" id="aMax" min="0" step="1" placeholder="Tage"> Tage</label>
    <input type="search" id="q" placeholder="Suchen in allen Spalten …">
    <button id="colBtn" type="button">Spalten ▾</button>
    <button id="resetBtn" type="button">Alle Filter zurücksetzen</button>
    <span class="count" id="cnt"></span>
  </div>

  <div class="wrap">
    <table id="t"><thead></thead><tbody></tbody></table>
  </div>

  <ul class="legend">
    <li>Sortieren: Spaltenname anklicken. Filtern: ▾ in der Spaltenüberschrift, dort einzelne Werte an- oder abwählen (wie in Excel) oder „Alle auswählen“ und „Auswahl aufheben“.</li>
    <li>Die Spalten richten sich nach dem, was die Inserate hergeben. Merkmale der Kategorie (z. B. RAM, Speicher, Farbe) kommen von der Anzeigenseite, Generation, Prozessor, Grafikkarte, RAM stammen aus dem Anzeigentext („abgeleitet“ = aus Prozessor und Kernzahl geschlossen). Mit * markierte Werte sind aus dem Text gelesen und können falsch sein; ohne * hat der Verkäufer sie als Merkmal eingetragen. „(leer)“ = nicht angegeben.</li>
    <li>VRAM: <span class="tag t-ok">Zahl</span> steht im Inserat oder folgt aus dem GPU-Namen, <span class="tag t-model">≥ n GB (Modell)</span> folgt aus dem Gerät, <span class="tag t-warn">offen</span> nicht angegeben, beim Verkäufer erfragen.</li>
    <li>Preis wie angezeigt, „VB“ = Verhandlungsbasis. Ausgeblendet vor der Anzeige: __HIDDEN__ Inserate, die älter als das Alterslimit sind (weitere Angaben zur Suche oben unter dem Titel).</li>
  </ul>
</main>

<script nonce="__NONCE__">
const DATA = __DATA__;
const cols = DATA.cols, rows = DATA.rows;
const EMPTY = "(leer)";
const visible = {};           // Spalte sichtbar?
cols.forEach(c => visible[c.k] = c.vis);
const sel = {};               // Excel-Auswahl: Spalte -> Set erlaubter Werte (fehlt = alle)
let sortK = "age", sortDir = 1, openPop = null;

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const safeUrl = u => /^https:\\/\\/www\\.kleinanzeigen\\.de\\//.test(u) ? u : "#";
const val = (r, k) => { const t = r.t[k]; return t == null || t === "" ? EMPTY : t; };
const colByKey = Object.fromEntries(cols.map(c => [c.k, c]));

function passes(r, skip) {
  const pMin = document.getElementById("pMin").value, pMax = document.getElementById("pMax").value, aMax = document.getElementById("aMax").value;
  const price = r.n.price, age = r.n.age;
  if (pMin !== "" && !(price != null && price >= Number(pMin))) return false;
  if (pMax !== "" && !(price != null && price <= Number(pMax))) return false;
  if (aMax !== "" && !(age != null && age <= Number(aMax))) return false;
  const q = document.getElementById("q").value.toLowerCase().trim();
  if (q && !cols.some(c => (r.t[c.k] || "").toLowerCase().includes(q))) return false;
  for (const k in sel) { if (k !== skip && !sel[k].has(val(r, k))) return false; }
  return true;
}

function sortedRows(list) {
  const c = colByKey[sortK];
  return list.sort((a, b) => {
    const useNum = c && c.num;
    let x = useNum ? a.n[sortK] : val(a, sortK), y = useNum ? b.n[sortK] : val(b, sortK);
    const xe = x == null || x === EMPTY, ye = y == null || y === EMPTY;
    if (xe && ye) return 0;
    if (xe) return 1;     // leere Werte immer ans Ende
    if (ye) return -1;
    return (useNum ? x - y : String(x).localeCompare(String(y), "de")) * sortDir;
  });
}

function cell(c, r) {
  const t = r.t[c.k];
  if (c.kind === "title") return `<td><a href="${esc(safeUrl(r.url))}" target="_blank" rel="noopener noreferrer">${esc(t)}</a></td>`;
  if (c.k === "vram") {
    if (t == null) return "<td class=\\"num\\">–</td>";
    const cls = t === "offen" ? "t-warn" : t.startsWith("≥") ? "t-model" : "t-ok";
    return `<td class="num"><span class="tag ${cls}">${esc(t)}</span></td>`;
  }
  const cls = c.num ? ' class="num"' : "";
  return `<td${cls}>${t == null || t === "" ? "–" : esc(t)}</td>`;
}

function render() {
  const shown = cols.filter(c => visible[c.k]);
  const head = "<tr>" + shown.map(c => {
    const f = c.filter === "list" ? `<button class="fb" data-k="${esc(c.k)}" type="button" title="Filtern">▾</button>` : "";
    const cls = (sortK === c.k ? (sortDir === 1 ? "s-asc" : "s-desc") : "") + (sel[c.k] ? " filtered" : "");
    return `<th class="${cls}"><span class="lab ar" data-k="${esc(c.k)}">${esc(c.label)}</span>${f}</th>`;
  }).join("") + "</tr>";
  document.querySelector("#t thead").innerHTML = head;
  const list = sortedRows(rows.filter(r => passes(r, null)));
  document.querySelector("#t tbody").innerHTML = list.map(r => "<tr>" + shown.map(c => cell(c, r)).join("") + "</tr>").join("");
  const active = Object.keys(sel).map(k => colByKey[k] && colByKey[k].label).filter(Boolean);
  document.getElementById("cnt").textContent = list.length + " von " + rows.length + " Inseraten" + (active.length ? " · Filter: " + active.join(", ") : "");
}

function closePop() { if (openPop) { openPop.remove(); openPop = null; } }
function place(pop, anchor) {
  document.body.appendChild(pop);
  const r = anchor.getBoundingClientRect();
  pop.style.top = (window.scrollY + r.bottom + 4) + "px";
  pop.style.left = Math.max(8, Math.min(window.scrollX + r.left, window.scrollX + document.documentElement.clientWidth - 280)) + "px";
  openPop = pop;
}

function filterPop(k, anchor) {
  closePop();
  const c = colByKey[k];
  // verfügbare Werte (unter Berücksichtigung der anderen Filter) mit Anzahl
  let counts = new Map();
  const recount = () => {
    counts = new Map();
    rows.filter(r => passes(r, k)).forEach(r => { const v = val(r, k); counts.set(v, (counts.get(v) || 0) + 1); });
  };
  recount();
  const numOf = new Map();
  rows.forEach(r => { if (r.n[k] != null) numOf.set(val(r, k), r.n[k]); });
  const all = new Set(rows.map(r => val(r, k)));
  let values = [...all].sort((a, b) => {
    if (a === EMPTY) return 1;
    if (b === EMPTY) return -1;
    if (c.num && numOf.has(a) && numOf.has(b) && numOf.get(a) !== numOf.get(b)) return numOf.get(a) - numOf.get(b);
    return String(a).localeCompare(String(b), "de");
  });
  const pop = document.createElement("div");
  pop.className = "pop";
  pop.innerHTML = `<input type="search" placeholder="Werte suchen …"><div class="opts"></div>
    <div class="row"><button type="button" data-a="all">Alle auswählen</button><button type="button" data-a="none">Auswahl aufheben</button></div>`;
  const opts = pop.querySelector(".opts"), search = pop.querySelector("input");
  const current = () => sel[k] || new Set(values);
  const shownValues = () => values.filter(v => v.toLowerCase().includes(search.value.toLowerCase()));
  function draw() {
    recount();
    const q = search.value.toLowerCase();
    opts.innerHTML = "";
    values.filter(v => v.toLowerCase().includes(q)).forEach(v => {
      const row = document.createElement("label");
      row.className = "opt";
      const cb = document.createElement("input");
      cb.type = "checkbox"; cb.checked = current().has(v);
      cb.addEventListener("change", () => {
        const s = new Set(current());
        cb.checked ? s.add(v) : s.delete(v);
        if (s.size === values.length) delete sel[k]; else sel[k] = s;
        render(); recount(); [...opts.querySelectorAll(".n")].forEach((el, i) => { el.textContent = counts.get(shownValues()[i]) || 0; });
      });
      const t = document.createElement("span"); t.textContent = v;
      const n = document.createElement("span"); n.className = "n"; n.textContent = counts.get(v) || 0;
      row.append(cb, t, n); opts.appendChild(row);
    });
  }
  // wie in Excel: wirkt auf die gerade angezeigten (gesuchten) Werte
  pop.querySelector('[data-a="all"]').addEventListener("click", () => {
    const s = new Set(current()); shownValues().forEach(v => s.add(v));
    if (s.size === values.length) delete sel[k]; else sel[k] = s;
    render(); draw();
  });
  pop.querySelector('[data-a="none"]').addEventListener("click", () => {
    const s = new Set(current()); shownValues().forEach(v => s.delete(v));
    sel[k] = s; render(); draw();
  });
  search.addEventListener("input", draw);
  draw(); place(pop, anchor); search.focus();
}

function colPop(anchor) {
  closePop();
  const pop = document.createElement("div");
  pop.className = "pop"; pop.style.width = "min(640px, 94vw)";
  pop.innerHTML = '<div class="cols"></div>';
  const box = pop.querySelector(".cols");
  cols.forEach(c => {
    const l = document.createElement("label"); l.className = "opt";
    const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = visible[c.k];
    cb.addEventListener("change", () => { visible[c.k] = cb.checked; render(); });
    const t = document.createElement("span"); t.textContent = c.label;
    const n = document.createElement("span"); n.className = "n"; n.textContent = Math.round(c.cov * 100) + " %";
    l.append(cb, t, n); box.appendChild(l);
  });
  place(pop, anchor);
}

document.addEventListener("click", e => {
  const lab = e.target.closest(".lab"), fb = e.target.closest(".fb");
  if (lab) { closePop(); const k = lab.dataset.k; if (k === sortK) sortDir = -sortDir; else { sortK = k; sortDir = 1; } render(); return; }
  if (fb) { filterPop(fb.dataset.k, fb); e.stopPropagation(); return; }
  if (e.target.id === "colBtn") { colPop(e.target); e.stopPropagation(); return; }
  if (openPop && !openPop.contains(e.target)) closePop();
});
document.getElementById("resetBtn").addEventListener("click", () => {
  Object.keys(sel).forEach(k => delete sel[k]);
  ["pMin", "pMax", "aMax", "q"].forEach(i => document.getElementById(i).value = "");
  render();
});
["pMin", "pMax", "aMax", "q"].forEach(i => document.getElementById(i).addEventListener("input", render));
render();
</script>
</body>
</html>
"""
