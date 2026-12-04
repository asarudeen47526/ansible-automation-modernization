/* Side-by-side and unified diff rendering (shared by the file drawer and the Rules page).
   ops: [" ", text] unchanged · ["-", text] removed · ["+", text] added · ["@", oldStart, newStart] hunk start */
"use strict";

function lineOps(a, b) {
  // longest common subsequence over lines
  const n = a.length, m = b.length, L = Array.from({length: n + 1}, () => new Int32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const ops = []; let i = 0, j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { ops.push([" ", a[i]]); i++; j++; }
    else if (i < n && (j >= m || L[i + 1][j] >= L[i][j + 1])) { ops.push(["-", a[i]]); i++; }
    else { ops.push(["+", b[j]]); j++; }
  }
  return ops;
}

function opsFromUnified(d) {
  const ops = []; let body = false;
  for (const l of d.split("\n")) {
    const h = l.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (h) { ops.push(["@", +h[1], +h[2]]); body = true; continue; }
    if (!body || l === "" || l.startsWith("\\")) continue;
    ops.push([l[0], l.slice(1)]);
  }
  return ops;
}

/** Rule ids of the blocks that overlap old lines [o1,o2] or new lines [n1,n2] (empty range = position). */
function blockRules(blocks, o1, o2, n1, n2) {
  const ov = (a1, a2, b1, b2) => a1 <= Math.max(b2, b1) && b1 <= Math.max(a2, a1);
  const out = new Set();
  for (const b of blocks || []) {
    if (ov(o1, o2, b.old_start, b.old_end) || ov(n1, n2, b.new_start, b.new_end)) b.rules.forEach(r => out.add(r));
  }
  return [...out].sort();
}
const ruleBadges = rules => rules.map(r => `<span class="rule-badge">${esc(r)}</span>`).join("");

/**
 * Two aligned panes. Options: collapse (fold long unchanged stretches, 4 lines of context), expandJs (onclick
 * for a folded stretch), blocks (from the API: changed blocks with rule ids; a badge row is shown above each).
 */
function sbsHtml(ops, capL, capR, {collapse = false, expandJs = "", blocks = null} = {}) {
  const L = [], R = []; let lo = 1, ro = 1, dels = [], adds = [];
  const flush = () => {
    if (!dels.length && !adds.length) return;
    if (blocks) {
      const rules = blockRules(blocks, lo, lo + dels.length - 1, ro, ro + adds.length - 1);
      if (rules.length) { L.push({c: "rules", rules}); R.push({c: "rules", rules: []}); }
    }
    for (let k = 0; k < Math.max(dels.length, adds.length); k++) {
      L.push(k < dels.length ? {no: lo++, t: dels[k], c: "del"} : {c: "pad"});
      R.push(k < adds.length ? {no: ro++, t: adds[k], c: "add"} : {c: "pad"});
    }
    dels = []; adds = [];
  };
  for (const op of ops) {
    if (op[0] === "@") { flush(); if (L.length) { L.push({c: "gap", t: "⋯"}); R.push({c: "gap", t: "⋯"}); } lo = op[1] || 1; ro = op[2] || 1; }
    else if (op[0] === "-") dels.push(op[1]);
    else if (op[0] === "+") adds.push(op[1]);
    else { flush(); L.push({no: lo++, t: op[1], c: ""}); R.push({no: ro++, t: op[1], c: ""}); }
  }
  flush();
  while (L.length && !L[L.length - 1].c && !R[R.length - 1].c && L[L.length - 1].t === "" && R[R.length - 1].t === "") { L.pop(); R.pop(); }
  let rowsL = L, rowsR = R;
  if (collapse && L.length > 60) {
    const ch = L.map((x, i) => !!x.c || !!R[i].c), CTX = 4;
    const show = ch.map((_, i) => ch.slice(Math.max(0, i - CTX), i + CTX + 1).some(Boolean));
    rowsL = []; rowsR = [];
    for (let i = 0; i < L.length;) {
      if (show[i]) { rowsL.push(L[i]); rowsR.push(R[i]); i++; continue; }
      let k = i; while (k < L.length && !show[k]) k++;
      const g = {c: "gap", t: `⋯ ${k - i} unchanged line${k - i > 1 ? "s" : ""}${expandJs ? " (click to show all)" : ""}`, js: expandJs};
      rowsL.push(g); rowsR.push(g); i = k;
    }
  }
  const pane = (cap, rows, side) => `<div class="code" onscroll="syncX(this)"><div class="cap">${esc(cap)}</div><pre>${rows.map(x =>
    x.c === "gap" ? `<span class="ln gap"${x.js ? ` role="button" tabindex="0" onclick="${x.js}"` : ""}>${esc(x.t)}</span>`
    : x.c === "pad" ? `<span class="ln pad"> </span>`
    : x.c === "rules" ? `<span class="ln rulebar">${x.rules.length ? ruleBadges(x.rules) : "&nbsp;"}</span>`
    : `<span class="ln ${x.c}"${side === "L" ? ` data-old="${x.no}"` : ""}><span class="no">${x.no}</span>${esc(x.t)}</span>`).join("")}</pre></div>`;
  return `<div class="sbs">${pane(capL, rowsL, "L")}${pane(capR, rowsR, "R")}</div>`;
}

/** Classic unified diff; each hunk header carries the rule ids of the blocks inside it. */
function unifiedHtml(d, blocks) {
  return `<pre class="diff">${d.split("\n").map(l => {
    const h = l.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/);
    if (h) {
      const o = +h[1], ol = h[2] === undefined ? 1 : +h[2], n = +h[3], nl = h[4] === undefined ? 1 : +h[4];
      const rules = blockRules(blocks, o, o + ol - 1, n, n + nl - 1);
      return `<span class="hunk">${esc(l)}</span>${rules.length ? " " + ruleBadges(rules) : ""}`;
    }
    const c = l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : "";
    return `<span class="${c}">${esc(l)}</span>`;
  }).join("\n")}</pre>`;
}

function syncX(el) { const o = [...el.parentElement.children].find(c => c !== el); if (o && o.scrollLeft !== el.scrollLeft) o.scrollLeft = el.scrollLeft; }
