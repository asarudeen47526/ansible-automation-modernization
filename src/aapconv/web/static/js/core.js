/* Core helpers: DOM, API calls, URL state and the page router. No framework; plain browser JavaScript. */
"use strict";

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
/** Escape text and show `code` spans the way the porting guides write them. */
const richText = s => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");
const fmtNum = n => (n ?? 0).toLocaleString();
const fmtTime = t => t ? new Date(t * 1000).toLocaleString() : "–";

async function api(path, opts = {}) {
  if (opts.json) {
    opts.method = opts.method || "POST";
    opts.headers = {"Content-Type": "application/json"};
    opts.body = JSON.stringify(opts.json);
  }
  const r = await fetch(path, opts);
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    throw new Error(typeof d.detail === "string" ? d.detail : (d.detail?.[0]?.msg || r.statusText));
  }
  return r.json();
}
const note = (el, cls, msg) => {
  const t = typeof el === "string" ? $(el) : el;
  if (t) t.innerHTML = msg ? `<div class="note ${cls}">${esc(msg)}</div>` : "";
};

/* ---------------- per-viewer preferences (best effort; the page works without storage) ---------------- */
const Prefs = {
  get(k, d) { try { const v = localStorage.getItem("aapconv." + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem("aapconv." + k, JSON.stringify(v)); } catch (e) { /* storage unavailable */ } },
};

/** An icon from the SVG sprite in index.html. */
const IC = name => `<svg class="i" aria-hidden="true"><use href="#i-${name}"/></svg>`;

/* ---------------- shell: status chips and collapsible navigation ---------------- */
function setChip(sel, state, text) {
  const c = $(sel); if (!c) return;
  c.querySelector(".led").className = "led " + state;
  c.querySelector("b").textContent = text;
}
async function health() {
  try {
    const h = await api("/api/health");
    $("#appVer").textContent = `v${h.version}`;
    setChip("#engineChip", h.engine_ready ? "ok" : "err", h.engine_ready ? "Ready" : "Not ready");
    setChip("#checksChip", h.load_checks ? "ok" : "warn", h.load_checks ? "Available" : "Not installed");
  } catch (e) {
    setChip("#engineChip", "err", "Unreachable");
  }
}
function setNavCollapsed(on) {
  document.body.classList.toggle("nav-c", on);
  const t = $("#navToggle");
  if (t) { t.setAttribute("aria-expanded", String(!on)); t.setAttribute("aria-label", on ? "Expand navigation" : "Collapse navigation"); }
  Prefs.set("navCollapsed", on);
}
document.addEventListener("DOMContentLoaded", () => {
  $$(".nav a").forEach(a => { const l = a.querySelector(".lbl"); if (l) a.title = l.textContent; });
  setNavCollapsed(!!Prefs.get("navCollapsed", false));
  $("#navToggle")?.addEventListener("click", () => setNavCollapsed(!document.body.classList.contains("nav-c")));
});

/* ---------------- URL state ---------------- */
const qs = () => new URLSearchParams(location.search);
/** Merge `changes` into the query string (null/"" removes a key). push=true adds a history entry. */
function setQuery(changes, {push = false, path = location.pathname} = {}) {
  const p = path === location.pathname ? qs() : new URLSearchParams();
  for (const [k, v] of Object.entries(changes)) {
    if (v === null || v === undefined || v === "") p.delete(k); else p.set(k, v);
  }
  const s = p.toString(), url = path + (s ? "?" + s : "");
  if (url === location.pathname + location.search) return;
  history[push ? "pushState" : "replaceState"](history.state, "", url);
}

/* ---------------- router ---------------- */
const ROUTES = {"/": "conversions", "/coverage": "coverage", "/runs": "runs", "/test": "test", "/rules": "rules",
                "/architecture": "architecture", "/settings": "settings"};
const Pages = {};          // name -> {enter(params), leave()}
let currentPage = null;

function navigate(url, {replace = false} = {}) {
  history[replace ? "replaceState" : "pushState"](null, "", url);
  route();
}
function route() {
  const name = ROUTES[location.pathname] || "conversions";
  if (currentPage && currentPage !== name) Pages[currentPage]?.leave?.();
  $$(".page").forEach(p => p.classList.toggle("hidden", p.id !== "page-" + name));
  $$(".nav a").forEach(a => {
    const on = ROUTES[a.getAttribute("href")] === name;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const entering = currentPage !== name;
  currentPage = name;
  document.title = `${$("#page-" + name)?.dataset.title || "aapconv"} · aapconv`;
  Pages[name]?.enter?.(qs(), entering);
}
window.addEventListener("popstate", route);
document.addEventListener("click", e => {
  const a = e.target.closest("a[data-link]");
  if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
  e.preventDefault();
  navigate(a.getAttribute("href"));
});

/* ---------------- global search (top bar) ---------------- */
const RULE_ID = /^(R\d+|F\d+|[BC]2\d\d-\d\d|COL-\d\d|ENV-\d\d)$/i;
function globalSearch(text) {
  const t = text.trim();
  if (!t) return;
  navigate(RULE_ID.test(t) ? `/?rule=${encodeURIComponent(t.toUpperCase())}` : `/?q=${encodeURIComponent(t)}`);
}
document.addEventListener("keydown", e => {
  if (e.key === "/" && !e.target.closest("input,textarea,select,[contenteditable]")) { e.preventDefault(); $("#gsearch")?.focus(); }
});

/* ---------------- shared badges ---------------- */
const STATE_LABEL = {CERTIFIED: "Certified", REVIEW: "Review", NOT_CONVERTED: "Not converted"};
const stateBadge = s => `<span class="badge st-${esc(s)}">${esc(STATE_LABEL[s] || s)}</span>`;
const tierPill = t => `<span class="pill t-${esc(t)}">${esc(t)}</span>`;
const CHECK_STATUS = {passed: "Pass", failed: "Fail", "not-run": "Not run"};
const checkBadge = s => `<span class="badge ck-${esc(s)}">${esc(CHECK_STATUS[s] || s)}</span>`;
