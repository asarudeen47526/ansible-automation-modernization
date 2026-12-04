/* Coverage (/coverage): every item of the Ansible 2.10-2.16 porting guides, in the guides' own structure,
   and the rules mapped to each. Data: GET /api/coverage (static files in data/, nothing fetched at runtime).
   URL: ?v=<tab>&status=&action=&tier=&scope=&q=&rule=<id> (rule opens the rule drawer). */
"use strict";

const Cov = (() => {
  let data = null, loadedAt = 0;
  const drawer = new Drawer("rule");
  const ACTION_LABEL = {AUTO_FIX: "Auto-fix", FLAG_REVIEW: "Flag review", INFO: "Info"};
  const FILTERS = ["status", "action", "tier", "scope", "q"];

  async function load(force = false) {
    if (data && !force && Date.now() - loadedAt < 15000) return data;
    data = await api("/api/coverage");
    loadedAt = Date.now();
    return data;
  }

  function renderBanner(d) {
    const e = d.errors || {};
    const parts = [];
    if (e.missing_rules?.length) parts.push(`<b>Unknown rule IDs in data/porting_guide_coverage.yaml</b> (not in data/ansible_2.9_to_2.16_rules.yaml):
      ${e.missing_rules.map(r => `<code>${esc(r)}</code>`).join(" ")}`);
    if (e.duplicate_items?.length) parts.push(`<b>Duplicate item IDs:</b> ${e.duplicate_items.map(r => `<code>${esc(r)}</code>`).join(" ")}`);
    if (e.coverage_file) parts.push(`<b>Coverage file could not be loaded:</b> ${esc(e.coverage_file.join(" "))}`);
    if (e.rules_file) parts.push(`<b>Rules file could not be loaded:</b> ${esc(e.rules_file.join(" "))}`);
    $("#covBanner").innerHTML = parts.length ? `<div class="note err" role="alert" id="covError">${parts.join("<br>")}</div>` : "";
  }

  function renderHeader(d) {
    const t = d.totals;
    if (!t) { $("#covHeader").innerHTML = ""; return; }
    const st = (k, cls) => `<button class="kpi kpi-btn ${cls}" onclick="Cov.toggle('status','${k}')" aria-pressed="${qs().get("status") === k}">
      <div class="l">${esc(d.status_labels[k])}</div><div class="v">${fmtNum(t.by_status[k])}</div></button>`;
    $("#covHeader").innerHTML = `
      <div class="kpi kpi-hero"><div class="l">Overall coverage</div><div class="v">${t.percent}%</div>
        <div class="sub">${fmtNum(t.mapped)} of ${fmtNum(t.items)} items have at least one rule</div></div>
      <div class="kpi"><div class="l">Guide items</div><div class="v">${fmtNum(t.guide_items)}</div><div class="sub">+ ${fmtNum(t.extra_items)} other changes</div></div>
      ${st("auto_fix", "cov-auto_fix")}${st("review", "cov-review")}${st("info", "cov-info")}${st("not_mapped", "cov-not_mapped")}
      <div class="kpi"><div class="l">Last validated</div><div class="v sm">${d.validated_at ? esc(new Date(d.validated_at).toLocaleString()) : "–"}</div>
        <div class="sub">${d.has_scan_data ? "File counts from the latest runs" : "No scan results yet"}</div></div>`;
  }

  function matches(item, p) {
    const status = p.get("status"), action = p.get("action"), tier = p.get("tier"), scope = p.get("scope");
    const q = (p.get("q") || "").trim().toLowerCase();
    if (status && item.status !== status) return false;
    if (action && !item.actions.includes(action)) return false;
    if (tier && !item.tiers.includes(tier)) return false;
    if (scope && !item.scopes.includes(scope)) return false;
    if (q && !(item.text.toLowerCase().includes(q) || item.id.toLowerCase().includes(q) || item.rules.some(r => r.toLowerCase().includes(q)))) return false;
    return true;
  }

  function chip(rid) {
    const r = data.rules[rid];
    const cls = r ? `act-${r.action}` : "act-missing";
    return `<button class="rule-chip ${cls}" data-rule="${esc(rid)}" title="${esc(r ? `${ACTION_LABEL[r.action]} · ${r.tier} · ${r.change}` : "Unknown rule")}">${esc(rid)}</button>`;
  }

  function itemRow(it) {
    const found = it.found_in == null ? "" : it.found_in
      ? `<a class="found" href="/?rule=${encodeURIComponent(it.rules[0])}" data-link title="Open Conversions filtered by ${esc(it.rules.join(", "))}">Found in ${fmtNum(it.found_in)} file${it.found_in === 1 ? "" : "s"}</a>`
      : `<span class="found none">Found in 0 files</span>`;
    return `<li class="cov-item" data-item="${esc(it.id)}">
      <div class="cov-text"><span class="cov-id">${esc(it.id)}</span> ${richText(it.text)}</div>
      <div class="cov-meta">
        <span class="chips">${it.rules.map(chip).join("") || `<span class="muted">no rule</span>`}</span>
        <span class="tiers">${it.tiers.map(tierPill).join(" ")}</span>
        <span class="badge cov-${it.status}">${esc(it.status_label)}</span>
        ${found}
      </div></li>`;
  }

  /** Sections in YAML order; "Parent > Child" nests under the most recent parent of that name. */
  function sectionsHtml(tab, p) {
    const filtering = FILTERS.some(k => p.get(k));
    const tree = [];
    for (const s of tab.sections) {
      const items = s.items.filter(i => matches(i, p));
      const node = {s, items, children: []};
      if (s.level === 0) tree.push(node);
      else {
        let parent = [...tree].reverse().find(n => n.s.name === s.parent);
        if (!parent) { parent = {s: {name: s.parent, title: s.parent, level: 0, items: [], no_notable_changes: false}, items: [], children: []}; tree.push(parent); }
        parent.children.push(node);
      }
    }
    const visible = n => n.items.length || n.children.some(visible) || !filtering;
    const body = n => `${n.s.description ? `<p class="hint">${esc(n.s.description)}</p>` : ""}
      ${n.s.no_notable_changes ? `<p class="no-notable">No notable changes</p>` : ""}
      ${n.items.length ? `<ul class="cov-items">${n.items.map(itemRow).join("")}</ul>` : ""}`;
    const sec = (n, lvl) => `<details class="cov-sec lvl${lvl}" open data-section="${esc(n.s.name)}">
      <summary><span class="${lvl ? "h4" : "h3"}">${esc(lvl ? n.s.title : n.s.name)}</span>${n.items.length ? `<span class="count">${n.items.length}</span>` : ""}</summary>
      ${body(n)}${n.children.filter(visible).map(c => sec(c, lvl + 1)).join("")}</details>`;
    const out = tree.filter(visible).map(n => sec(n, 0)).join("");
    return out || `<div class="empty">No items match these filters.</div>`;
  }

  function currentTab(p) {
    const key = p.get("v");
    return data.tabs.find(t => t.key === key) || data.tabs[0];
  }

  function render() {
    const p = qs();
    renderBanner(data);
    renderHeader(data);
    if (!data.tabs?.length) { $("#covTabs").innerHTML = ""; $("#covBody").innerHTML = ""; return; }
    const tab = currentTab(p);
    $("#covTabs").innerHTML = data.tabs.map(t => {
      const n = t.sections.reduce((a, s) => a + s.items.filter(i => matches(i, p)).length, 0);
      return `<button role="tab" id="covtab-${esc(t.key)}" aria-selected="${t === tab}" tabindex="${t === tab ? 0 : -1}" aria-controls="covBody"
        data-tab="${esc(t.key)}">${esc(t.label)}<span class="count">${n}</span></button>`;
    }).join("");
    const opts = (id, values, all) => {
      const el = $(id), cur = p.get(id.slice(5)) || "";
      el.innerHTML = `<option value="">${all}</option>` + values.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
      el.value = cur;
    };
    opts("#cov_status", Object.entries(data.status_labels), "All statuses");
    opts("#cov_action", Object.entries(ACTION_LABEL), "All actions");
    opts("#cov_tier", ["T1", "T2", "T3", "INFO"].map(t => [t, t]), "All tiers");
    const scopes = [...new Set(Object.values(data.rules).map(r => r.scope))].sort();
    opts("#cov_scope", scopes.map(s => [s, s]), "All scopes");
    if (document.activeElement !== $("#cov_q")) $("#cov_q").value = p.get("q") || "";
    $("#covBody").setAttribute("aria-labelledby", `covtab-${tab.key}`);
    $("#covBody").innerHTML = `<div class="guide-head"><h2>${esc(tab.title)}</h2>${tab.url
      ? `<a class="ext" href="${esc(tab.url)}" target="_blank" rel="noopener noreferrer" aria-label="Open the official ${esc(tab.title)}" title="Official guide">↗</a>` : ""}</div>
      ${sectionsHtml(tab, p)}`;
  }

  async function enter(p) {
    try { await load(); } catch (e) { $("#covBody").innerHTML = `<div class="note err">${esc(e.message)}</div>`; return; }
    render();
    const rid = p.get("rule");
    if (rid) openRule(rid); else if (drawer.isOpen) drawer.close();
  }
  function leave() { if (drawer.isOpen) drawer.close(); }

  /* ---------------- rule drawer ---------------- */
  let ruleByPush = false;
  function openRule(rid, from) {
    const r = data.rules[rid];
    const fromItem = from?.closest("[data-item]")?.dataset.item;
    drawer.open({
      title: rid,
      subtitle: r ? `<span class="rule-chip act-${r.action}">${esc(ACTION_LABEL[r.action])}</span> ${tierPill(r.tier)} <span class="sub">ansible ${esc(r.version)} · ${esc(r.scope)}</span>` : "",
      render: () => r ? ruleHtml(rid, r) : `<div class="note err">Rule <code>${esc(rid)}</code> is not in the rules file.</div>`,
      onRequestClose: () => {
        if (ruleByPush) { ruleByPush = false; history.back(); } else { setQuery({rule: null}); drawer.close(); }
      },
      // looked up when the drawer closes: going Back re-renders the list, so the clicked element is replaced
      returnFocus: () => {
        const chip = `.rule-chip[data-rule="${CSS.escape(rid)}"]`;
        return (from && document.contains(from) ? from : null)
          || (fromItem ? $(`[data-item="${CSS.escape(fromItem)}"] ${chip}`, $("#covBody")) : null) || $(chip, $("#covBody"));
      },
    });
  }
  function ruleHtml(rid, r) {
    const items = data.tabs.flatMap(t => t.sections.flatMap(s => s.items.filter(i => i.rules.includes(rid)).map(i => ({t, s, i}))));
    const row = (k, v, code) => v ? `<dt>${k}</dt><dd>${code ? `<code>${esc(v)}</code>` : richText(v)}</dd>` : "";
    return `<dl class="meta wide">${row("Change", r.change)}${row("Detect", r.detect)}<dt>Action</dt><dd>${esc(ACTION_LABEL[r.action])} (<code>${esc(r.action)}</code>)</dd>
        <dt>Tier</dt><dd>${tierPill(r.tier)}</dd>${row("Fix", r.fix)}${row("Normalise", r.normalise)}${row("Source", r.source)}${row("Scope", r.scope, true)}${row("Version", r.version)}</dl>
      <h3>Guide items mapped to ${esc(rid)} (${items.length})</h3>
      <ul class="items">${items.map(({t, s, i}) => `<li><a href="/coverage?v=${encodeURIComponent(t.key)}" data-link>${esc(t.label)} · ${esc(s.name)}</a><br>${richText(i.text)}</li>`).join("") || "<li>None</li>"}</ul>
      <div class="row"><a class="btn ghost" href="/?rule=${encodeURIComponent(rid)}" data-link>Files where ${esc(rid)} fired →</a>
        <a class="btn ghost" href="/rules" data-link>Rules &amp; examples →</a></div>`;
  }

  /* ---------------- CSV export of the current view ---------------- */
  function exportCsv() {
    const p = qs(), tab = currentTab(p);
    const cell = v => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = [["version", "section", "item id", "item text", "rule ids", "action", "tier", "status", "files found"]];
    for (const s of tab.sections) for (const i of s.items.filter(x => matches(x, p))) {
      rows.push([tab.key === "other" ? "other" : tab.key, s.name, i.id, i.text, i.rules.join(" "), i.actions.join(" "), i.tiers.join(" "),
        i.status_label, i.found_in == null ? "" : i.found_in]);
    }
    const blob = new Blob(["﻿" + rows.map(r => r.map(cell).join(",")).join("\r\n") + "\r\n"], {type: "text/csv;charset=utf-8"});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `porting-guide-coverage-${tab.key}.csv`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function setF(k, v) { setQuery({[k]: v}); render(); }

  document.addEventListener("DOMContentLoaded", () => {
    for (const k of ["status", "action", "tier", "scope"]) $(`#cov_${k}`).onchange = e => setF(k, e.target.value);
    let t = null;
    $("#cov_q").oninput = e => { clearTimeout(t); t = setTimeout(() => setF("q", e.target.value.trim()), 200); };
    $("#cov_expand").onclick = () => $$("#covBody details").forEach(d => { d.open = true; });
    $("#cov_collapse").onclick = () => $$("#covBody details").forEach(d => { d.open = false; });
    $("#cov_csv").onclick = exportCsv;
    $("#cov_clear").onclick = () => { setQuery(Object.fromEntries(FILTERS.map(k => [k, null]))); render(); };
    $("#covTabs").addEventListener("click", e => {
      const b = e.target.closest("[data-tab]"); if (!b) return;
      setQuery({v: b.dataset.tab === data.tabs[0].key ? null : b.dataset.tab}, {push: true}); render(); $(`#covtab-${CSS.escape(b.dataset.tab)}`)?.focus();
    });
    $("#covTabs").addEventListener("keydown", e => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      const tabs = $$("#covTabs [role=tab]"), i = tabs.indexOf(document.activeElement);
      if (i < 0) return;
      tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length].click();
      e.preventDefault();
    });
    $("#covBody").addEventListener("click", e => {
      const c = e.target.closest(".rule-chip[data-rule]"); if (!c) return;
      const had = !!qs().get("rule");
      setQuery({rule: c.dataset.rule}, {push: !had});
      if (!had) ruleByPush = true;
      openRule(c.dataset.rule, c);
    });
  });

  Pages.coverage = {enter, leave};
  return {toggle(k, v) { setF(k, qs().get(k) === v ? "" : v); }, reload: () => load(true).then(render), drawer};
})();
