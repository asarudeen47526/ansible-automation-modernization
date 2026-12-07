/* Conversions (home page): every converted file of the latest run of each repo + branch.
   Filters, sort, page and scroll position live in the URL query string; the file drawer is ?file=<id>. */
"use strict";

const Conv = (() => {
  const FILTERS = ["lob", "repo", "branch", "status", "rule", "tier", "q", "job"];
  const COLS = [
    ["repo", "Repo"], ["branch", "Branch"], ["path", "File path"], ["status", "Status"],
    ["rules", "Rules applied"], ["findings", "Findings"], ["last_run", "Last run"],
  ];
  let data = null, listKey = null, loading = null, detail = null, detailId = null;
  let openedByPush = false, diffView = Prefs.get("diffView", "sbs"), diffAll = false, pendingLine = null;
  // approved fixes for the open file: {list, repo: count for the repository, loaded}; fix panel state per finding
  let appr = null, fix = {open: null, pick: {}, edit: {}, msg: {}};
  const drawer = new Drawer("file");
  const main = () => $("#main");

  /* ---------------- list ---------------- */
  function keyOf(p) {
    const o = new URLSearchParams();
    for (const k of [...FILTERS, "sort", "dir", "page", "size"]) if (p.get(k)) o.set(k, p.get(k));
    return o.toString();
  }

  async function load(p, {force = false} = {}) {
    const key = keyOf(p);
    if (!force && key === listKey && data) return data;
    listKey = key;
    const req = api("/api/files?" + key);
    loading = req;
    try {
      const d = await req;
      if (loading === req) data = d;
    } catch (e) {
      $("#convTable").innerHTML = `<div class="note err">${esc(e.message)}</div>`;
      throw e;
    }
    return data;
  }

  function syncInputs(p) {
    for (const k of ["lob", "repo", "branch", "status", "tier"]) $(`#f_${k}`).value = p.get(k) || "";
    if (document.activeElement !== $("#f_q")) $("#f_q").value = p.get("q") || "";
    if (document.activeElement !== $("#f_rule")) $("#f_rule").value = p.get("rule") || "";
    const job = p.get("job");
    $("#f_jobchip").innerHTML = job ? `<span class="chip">Run <code>${esc(job)}</code>
      <button class="chip-x" aria-label="Show all runs" onclick="Conv.setFilter('job','')">✕</button></span>` : "";
  }

  function fillFacets(f) {
    const opt = (id, vals, all) => {
      const el = $(id), cur = qs().get(id.slice(3)) || "";
      el.innerHTML = `<option value="">${all}</option>` + [...new Set([...vals, ...(cur ? [cur] : [])])]
        .map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
      el.value = cur;
    };
    opt("#f_lob", f.lobs, "All LOBs");
    opt("#f_repo", f.repos, "All repos");
    opt("#f_branch", f.branches, "All branches");
    $("#f_ruleList").innerHTML = f.rules.map(r => `<option value="${esc(r)}">`).join("");
  }

  function renderSummary(s) {
    const k = [["Repos", s.repos], ["Repo + branch", s.repo_branches], ["Files scanned", s.files_scanned],
      ["Certified", s.certified, "CERTIFIED"], ["Review", s.review, "REVIEW"], ["Not converted", s.not_converted, "NOT_CONVERTED"]];
    $("#convSummary").innerHTML = k.map(([l, v, st]) => st
      ? `<button class="kpi kpi-btn st-edge-${st}" onclick="Conv.setFilter('status','${qs().get("status") === st ? "" : st}')"
          aria-pressed="${qs().get("status") === st}"><div class="l">${l}</div><div class="v">${fmtNum(v)}</div></button>`
      : `<div class="kpi"><div class="l">${l}</div><div class="v">${fmtNum(v)}</div></div>`).join("");
  }

  function findingsCell(f) {
    const parts = ["T3", "T2", "T1", "INFO"].filter(t => f[t]).map(t => `<span class="pill t-${t}" title="${t} findings">${t} ${f[t]}</span>`);
    return parts.join(" ") || `<span class="muted">0</span>`;
  }

  function renderTable() {
    const d = data, p = qs();
    if (!d) return;
    renderSummary(d.summary);
    fillFacets(d.facets);
    if (!d.total) {
      const any = FILTERS.some(k => p.get(k));
      $("#convTable").innerHTML = `<div class="empty">${any ? "No files match these filters. <a href=\"/\" data-link>Clear filters</a>"
        : "No conversions yet. <a href=\"/runs?new=1\" data-link>Start a conversion</a> to see its files here."}</div>`;
      $("#convPager").innerHTML = "";
      return;
    }
    const sortKey = d.sort, dir = d.dir;
    const th = ([k, label]) => {
      const on = k === sortKey, aria = on ? (dir === "asc" ? "ascending" : "descending") : "none";
      return `<th scope="col" aria-sort="${aria}"><button class="sort" data-sort="${k}">${label}<span class="arrow" aria-hidden="true">${on ? (dir === "asc" ? "▲" : "▼") : "↕"}</span></button></th>`;
    };
    const open = p.get("file");
    $("#convTable").innerHTML = `<table class="grid-table" aria-label="Converted files" aria-rowcount="${d.total}">
      <thead><tr>${COLS.map(th).join("")}</tr></thead><tbody>${d.rows.map((r, i) => `
      <tr tabindex="0" data-id="${esc(r.id)}" aria-rowindex="${(d.page - 1) * d.size + i + 2}" class="${r.id === open ? "sel" : ""}">
        <td class="nowrap">${esc(r.repo)}${r.lob !== "UNASSIGNED" ? `<div class="sub">${esc(r.lob)}</div>` : ""}</td>
        <td class="nowrap">${esc(r.branch)}</td>
        <td class="path"><code>${esc(r.path)}</code></td>
        <td>${stateBadge(r.status)}</td>
        <td title="${esc(r.rules_applied.join(", "))}">${r.rules_applied.length}${r.rules_applied.length ? ` <span class="sub">${esc(r.rules_applied.slice(0, 3).join(" "))}${r.rules_applied.length > 3 ? " …" : ""}</span>` : ""}</td>
        <td class="nowrap">${findingsCell(r.findings)}</td>
        <td class="nowrap sub">${fmtTime(r.last_run)}</td>
      </tr>`).join("")}</tbody></table>`;
    const from = (d.page - 1) * d.size + 1, to = Math.min(d.total, d.page * d.size);
    $("#convPager").innerHTML = `<span>${fmtNum(from)}–${fmtNum(to)} of ${fmtNum(d.total)} files</span>
      <label class="sr" for="f_size">Rows per page</label>
      <select id="f_size" onchange="Conv.setPageSize(this.value)">${[25, 50, 100, 200].map(n => `<option ${n === d.size ? "selected" : ""}>${n}</option>`).join("")}</select>
      <button class="btn ghost" ${d.page <= 1 ? "disabled" : ""} onclick="Conv.goPage(${d.page - 1})">‹ Previous</button>
      <span>Page ${d.page} of ${d.pages}</span>
      <button class="btn ghost" ${d.page >= d.pages ? "disabled" : ""} onclick="Conv.goPage(${d.page + 1})">Next ›</button>`;
  }

  /* ---------------- page lifecycle ---------------- */
  let restoreY = true;
  async function enter(p, entering) {
    syncInputs(p);
    if (entering) restoreY = true;
    try { await load(p); } catch (e) { return; }
    renderTable();
    if (restoreY) {
      restoreY = false;
      const y = +(qs().get("y") || 0);
      requestAnimationFrame(() => { main().scrollTop = y; });
    }
    const file = p.get("file");
    if (file) openFile(file);
    else if (drawer.isOpen) drawer.close();
  }
  function leave() { if (drawer.isOpen) drawer.close(); }

  function refreshFromUrl() { enter(qs(), false); }

  function setFilter(k, v) {
    setQuery({[k]: v, page: null, y: null});
    main().scrollTop = 0;
    refreshFromUrl();
  }
  function goPage(n) { setQuery({page: n > 1 ? n : null, y: null}, {push: true}); main().scrollTop = 0; refreshFromUrl(); }
  function setPageSize(n) { setQuery({size: n, page: null}); refreshFromUrl(); }
  function sortBy(k) {
    const p = qs(), cur = data?.sort || "path", dir = data?.dir || "asc";
    const nd = k === cur ? (dir === "asc" ? "desc" : "asc") : (k === "last_run" || k === "findings" || k === "rules" ? "desc" : "asc");
    setQuery({sort: k === "path" && nd === "asc" ? null : k, dir: nd === "asc" ? null : nd, page: null});
    refreshFromUrl();
    void p;
  }

  /* ---------------- drawer ---------------- */
  const rowEl = id => $$("#convTable tr[data-id]").find(t => t.dataset.id === id);

  function openRow(id) {
    if (qs().get("file") === id) return;
    const had = !!qs().get("file");
    setQuery({file: id, tab: null}, {push: !had});
    if (!had) openedByPush = true;
    openFile(id);
  }

  function requestClose() {
    if (openedByPush) { openedByPush = false; history.back(); }   // popstate -> route -> enter -> close
    else { setQuery({file: null, tab: null}); drawer.close(); markSelected(null); }
  }

  function neighbours(id) {
    const rows = data?.rows || [], i = rows.findIndex(r => r.id === id);
    const prev = i > 0 ? () => step(rows[i - 1].id) : (i === 0 && data.page > 1 ? () => stepPage(data.page - 1, "last") : null);
    const next = i >= 0 && i < rows.length - 1 ? () => step(rows[i + 1].id) : (i === rows.length - 1 && data.page < data.pages ? () => stepPage(data.page + 1, "first") : null);
    return {prev, next};
  }
  function step(id) { setQuery({file: id}); openFile(id); }
  async function stepPage(page, which) {
    setQuery({page: page > 1 ? page : null});
    await load(qs());
    renderTable();
    const r = which === "first" ? data.rows[0] : data.rows[data.rows.length - 1];
    if (r) step(r.id);
  }
  function markSelected(id) {
    $$("#convTable tr.sel").forEach(t => t.classList.remove("sel"));
    const t = id && rowEl(id);
    if (t) { t.classList.add("sel"); t.scrollIntoView({block: "nearest"}); }
  }

  async function openFile(id) {
    markSelected(id);
    const tab = qs().get("tab") || "diff";
    const row = data?.rows.find(r => r.id === id);
    const base = {
      title: row ? row.path : id.slice(id.indexOf(":") + 1),
      subtitle: row ? subtitle(row.repo, row.branch, row.status) : "",
      tabs: [{id: "diff", label: "Diff"}, {id: "findings", label: "Findings"}, {id: "checks", label: "Checks"}, {id: "certificate", label: "Certificate"}],
      tab,
      nav: neighbours(id),
      render: renderTab,
      afterRender: afterTab,
      onTab: t => setQuery({tab: t === "diff" ? null : t}),
      onRequestClose: requestClose,
      returnFocus: () => rowEl(id) || $("#f_q"),
    };
    if (detailId !== id) { detail = null; diffAll = false; appr = null; fix = {open: null, pick: {}, edit: {}, msg: {}}; }
    detailId = id;
    drawer.open(base);
    if (!detail) {
      try {
        const d = await api("/api/files/detail?id=" + encodeURIComponent(id));
        if (detailId !== id) return;
        detail = d;
        const f = d.file;
        drawer.refresh({title: f.path, subtitle: subtitle(d.job.repo, d.job.branch, f.state, f.kind)});
      } catch (e) {
        if (detailId !== id) return;
        detail = {error: e.message};
        drawer.refresh({});
      }
    }
  }

  function subtitle(repo, branch, state, kind) {
    return `<span>${esc(repo)}</span><span class="dot">·</span><span>branch <b>${esc(branch)}</b></span>
      <span class="dot">·</span>${stateBadge(state)}${kind ? `<span class="dot">·</span><span class="sub">${esc(kind)}</span>` : ""}`;
  }

  function renderTab(tab) {
    if (!detail) return `<div class="empty">Loading…</div>`;
    if (detail.error) return `<div class="note err">${esc(detail.error)}</div>`;
    return ({diff: tabDiff, findings: tabFindings, checks: tabChecks, certificate: tabCert}[tab] || tabDiff)();
  }

  function tabDiff() {
    const f = detail.file, j = detail.job;
    const d = f.full_diff || f.diff;
    const left = `Original · ${j.branch}`, right = `Converted · aap216/${j.branch}`;
    const dl = j.mode === "convert"
      ? `<a class="btn ghost" href="/api/jobs/${encodeURIComponent(j.job)}/converted/${f.path.split("/").map(encodeURIComponent).join("/")}">${IC("download")}Download converted file</a>` : "";
    let h = `<div class="toolbar"><div class="seg-tabs" role="group" aria-label="Diff view">
        <button class="${diffView === "sbs" ? "on" : ""}" aria-pressed="${diffView === "sbs"}" onclick="Conv.setDiffView('sbs')">Side by side</button>
        <button class="${diffView === "uni" ? "on" : ""}" aria-pressed="${diffView === "uni"}" onclick="Conv.setDiffView('uni')">Unified</button></div>
        <span class="grow"></span>${dl}</div>`;
    if (d) {
      const rules = [...new Set(f.blocks.flatMap(b => b.rules))];
      if (rules.length) h += `<div class="hint">Each changed block is marked with the rule that made the change: ${ruleBadges(rules)}</div>`;
      h += diffView === "sbs"
        ? sbsHtml(opsFromUnified(d), left, right, {collapse: !diffAll, expandJs: "Conv.expandDiff()", blocks: f.blocks})
        : unifiedHtml(f.diff || d, f.blocks);
    } else if (f.source != null) {
      h += `<div class="note ok">No changes in this file${f.state === "REVIEW" ? ": the code behind each finding is left unchanged for a person to fix" : ""}.</div>`;
      const lines = f.source.split("\n");
      h += sbsHtml(lines.map(t => [" ", t]), `${left} (unchanged)`, `aap216/${j.branch} (unchanged)`, {collapse: !diffAll, expandJs: "Conv.expandDiff()"});
    } else {
      h += `<div class="note ok">No textual changes in this file${f.findings.length ? "; see the Findings tab" : ""}.</div>`;
    }
    if ((f.changes || []).length) {
      h += `<h3>Automatic changes (${f.changes.length})</h3><ul class="items">${f.changes.map(c =>
        `<li class="chg"><button class="link" onclick="Conv.gotoLine(${+c.line})">L${+c.line}</button> <span class="rule-badge">${esc(c.rule)}</span> ${esc(c.message)}</li>`).join("")}</ul>`;
    }
    return h;
  }

  async function loadApprovals() {
    const j = detail.job, path = detail.file.path;
    try {
      const all = await api(`/api/approvals?job=${encodeURIComponent(j.job)}`);
      appr = {list: all.filter(a => a.path === path), repo: all.length};
    } catch (e) { appr = {list: [], repo: 0, error: e.message}; }
    if (drawer.tab === "findings") drawer.refresh({});
  }
  const approvalFor = x => (appr?.list || []).find(a => a.rule_id === x.rule && a.finding === x.message);

  function tabFindings() {
    const fs = detail.file.findings || [];
    if (!fs.length) return `<div class="note ok">No findings in this file.</div>`;
    if (!appr) loadApprovals();
    const fixable = fs.filter(x => (x.suggestions || []).length).length;
    let h = "";
    if (fixable) {
      const mine = (appr?.list || []).length, all = appr?.repo || 0;
      h += `<div class="fix-banner"><div><b>${fixable} finding(s) need a person.</b> Choose or write a fix and approve it. Nothing is changed
          until you apply the approved fixes; the new run re-applies every rule, re-runs every check, and the certificate names who approved what.</div>
        ${all ? `<div class="row"><span class="sub">${mine} approved for this file · ${all} for this repository and branch</span><span class="grow"></span>
          <button class="btn primary" type="button" onclick="Conv.applyFixes()">Apply approved fixes (new run) →</button></div>` : ""}
        <div id="fixRunMsg"></div></div>`;
    }
    h += `<p class="hint">Select a finding to see its line in the diff.</p>
      <table class="grid-table compact"><thead><tr><th scope="col">Rule</th><th scope="col">Tier</th><th scope="col">Line</th><th scope="col">Message</th><th scope="col"><span class="sr-only">Fix</span></th></tr></thead><tbody>`;
    fs.forEach((x, i) => {
      const done = approvalFor(x), can = (x.suggestions || []).length;
      h += `<tr class="click" tabindex="0" data-line="${+x.line}" onclick="Conv.gotoLine(${+x.line})"
        onkeydown="if(event.key==='Enter')Conv.gotoLine(${+x.line})"><td><span class="rule-badge">${esc(x.rule)}</span></td><td>${tierPill(x.tier)}</td>
        <td>L${+x.line}</td><td>${esc(x.message)}</td>
        <td class="nowrap">${can ? (done
          ? `<button class="btn ghost sm fix-ok" type="button" onclick="event.stopPropagation();Conv.toggleFix(${i})" aria-expanded="${fix.open === i}">✓ Approved</button>`
          : `<button class="btn sm" type="button" onclick="event.stopPropagation();Conv.toggleFix(${i})" aria-expanded="${fix.open === i}">Fix…</button>`) : ""}</td></tr>`;
      if (fix.open === i) h += `<tr class="fix-row"><td colspan="5">${fixPanel(x, i)}</td></tr>`;
    });
    return h + `</tbody></table>`;
  }

  function fixPanel(x, i) {
    const sugs = x.suggestions, done = approvalFor(x);
    const k = fix.pick[i] ?? 0, s = sugs[k];
    const repl = s.kind === "edit" ? (fix.edit[i] ?? s.replacement) : s.replacement;
    const lines = s.original.replace(/\n$/, "").split("\n").length;
    let h = `<div class="fix-panel" onclick="event.stopPropagation()">`;
    if (done) h += `<div class="note ok"><b>Approved</b> by ${esc(done.approved_by)} on ${fmtTime(done.approved_at)}: ${esc(done.title || "hand edit")}.
        It is applied by the next “Apply approved fixes” run. <button class="link" type="button" onclick="Conv.revokeFix('${esc(done.id)}')">Revoke</button></div>`;
    h += `<fieldset class="fix-opts"><legend>Choose a fix</legend>${sugs.map((o, n) => `<label class="fix-opt ${n === k ? "on" : ""}">
        <input type="radio" name="fx${i}" ${n === k ? "checked" : ""} onchange="Conv.pickFix(${i},${n})">
        <span><b>${esc(o.title)}</b>${o.kind === "edit" ? "" : ` <span class="pill">rule-based suggestion</span>`}<small>${esc(o.explanation)}</small></span></label>`).join("")}</fieldset>`;
    h += `<div class="fix-cmp"><div><div class="fix-lbl">Now · line${lines > 1 ? `s ${s.line}–${s.line + lines - 1}` : ` ${s.line}`}</div><pre class="excerpt">${esc(s.original)}</pre></div>
      <div><div class="fix-lbl">After the fix</div>${s.kind === "edit"
        ? `<textarea class="fix-edit" rows="${Math.min(18, lines + 2)}" spellcheck="false" aria-label="Fixed code" oninput="Conv.editFix(${i}, this.value)">${esc(repl)}</textarea>`
        : `<pre class="excerpt fix-new">${esc(repl)}</pre>`}</div></div>`;
    h += `<div class="fix-form"><label>Approved by<input type="text" id="fxWho${i}" maxlength="100" value="${esc(Prefs.get("approver", ""))}" placeholder="Your name or ID"></label>
      <label class="grow">Note (optional)<input type="text" id="fxNote${i}" maxlength="1000" placeholder="Why this fix is right, ticket number…"></label>
      <button class="btn primary" type="button" onclick="Conv.approveFix(${i})">${done ? "Replace approval" : "Approve this fix"}</button></div>
      <div id="fxMsg${i}">${fix.msg[i] ? `<div class="note ${fix.msg[i][0]}">${esc(fix.msg[i][1])}</div>` : ""}</div></div>`;
    return h;
  }

  async function approveFix(i) {
    const x = detail.file.findings[i], s = x.suggestions[fix.pick[i] ?? 0];
    const who = ($("#fxWho" + i)?.value || "").trim(), note = ($("#fxNote" + i)?.value || "").trim();
    if (!who) { fix.msg[i] = ["err", "Enter who approves this fix."]; drawer.refresh({}); return; }
    Prefs.set("approver", who);
    const replacement = s.kind === "edit" ? (fix.edit[i] ?? s.replacement) : s.replacement;
    try {
      await api("/api/approvals", {json: {job: detail.job.job, path: detail.file.path, rule_id: x.rule, finding: x.message,
        line: s.line, original: s.original, replacement, suggestion: s.kind === "edit" ? null : s.id,
        title: s.kind === "edit" ? "" : s.title, approved_by: who, note}});
      fix.msg[i] = ["ok", "Approved. Apply the approved fixes to create a converted version that includes it."];
      appr = null;
    } catch (e) { fix.msg[i] = ["err", e.message]; }
    drawer.refresh({});
  }

  async function revokeFix(id) {
    try { await api(`/api/approvals/${encodeURIComponent(id)}`, {method: "DELETE"}); appr = null; drawer.refresh({}); }
    catch (e) { note("#fixRunMsg", "err", e.message); }
  }

  async function applyFixes() {
    try {
      const j = await api(`/api/jobs/${encodeURIComponent(detail.job.job)}/apply-approvals`, {method: "POST"});
      navigate(`/runs?job=${encodeURIComponent(j.id)}`);
    } catch (e) { note("#fixRunMsg", "err", e.message); }
  }

  function tabChecks() {
    return `<p class="hint">Static checks only: nothing is run against hosts or AAP. Syntax-check, ansible-lint and module checks run per branch; the lines below are the ones about this file.</p>` +
      detail.checks.map(c => `<div class="check"><div class="check-h">${checkBadge(c.status)}<b>${esc(c.label)}</b></div>
        <div class="check-s">${esc(c.summary)}</div>${c.excerpt.length ? `<pre class="excerpt">${esc(c.excerpt.join("\n"))}</pre>` : ""}</div>`).join("");
  }

  function tabCert() {
    const c = detail.certificate, j = detail.job, art = n => `/api/jobs/${encodeURIComponent(j.job)}/artifacts/${n}`;
    const RES = {CERTIFIED: "s-ok", INCOMPLETE: "s-warn", REVIEW: "s-review"};
    const fc = c.file_counts || {};
    return `<div class="row"><span class="pill ${RES[c.result] || ""}" style="font-size:13px">${esc(c.result || "–")}</span>
        <span class="grow"></span><a class="btn ghost" href="${art("certificate.json")}">${IC("download")}Certificate JSON</a>
        <a class="btn ghost" href="${art("report.html")}" target="_blank" rel="noopener">Certificate HTML ↗</a></div>
      <dl class="meta"><dt>Repository</dt><dd>${esc(c.repo)}</dd><dt>LOB</dt><dd>${esc(c.lob)}</dd><dt>Branch</dt><dd>${esc(c.branch)}</dd>
        <dt>Target branch</dt><dd>${esc(c.target_branch || `aap216/${c.branch}`)}</dd><dt>Source commit</dt><dd>${c.source_commit ? `<code>${esc(c.source_commit)}</code>` : "–"}</dd>
        <dt>aapconv</dt><dd>${esc(c.aapconv_version)}</dd><dt>Routing table</dt><dd><code>${esc((c.routing_sha256 || "").slice(0, 16))}…</code></dd>
        <dt>Files</dt><dd>${fmtNum(fc.ansible_files)} Ansible files · ${fmtNum(fc.certified)} certified · ${fmtNum(fc.converted)} converted · ${fmtNum(fc.review)} review</dd>
        <dt>Open review items</dt><dd>${fmtNum(c.review_items)}</dd></dl>
      <h3>Checks</h3>${(c.checks || []).map(k => `<div class="check-line">${checkBadge(k.status)} <b>${esc(k.name)}</b> <span class="sub">${esc(k.summary)}</span></div>`).join("")}
      ${(c.owner_test_items || []).length ? `<h3>Items for the owner to test</h3><ul class="items">${c.owner_test_items.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      <p class="hint">${esc(c.rollback || "")}</p>`;
  }

  function afterTab(tab, body) {
    if (tab === "diff" && pendingLine != null) {
      const line = pendingLine; pendingLine = null;
      const el = $(`.code [data-old="${line}"]`, body);
      if (el) { el.scrollIntoView({block: "center"}); el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1800); }
    }
  }

  function gotoLine(n) {
    pendingLine = n;
    diffAll = true;
    if (drawer.tab !== "diff") { drawer.selectTab("diff"); setQuery({tab: null}); } else drawer.refresh({});
  }

  /* ---------------- wiring ---------------- */
  document.addEventListener("DOMContentLoaded", () => {
    for (const k of ["lob", "repo", "branch", "status", "tier"]) $(`#f_${k}`).onchange = e => setFilter(k, e.target.value);
    let t = null;
    $("#f_q").oninput = e => { clearTimeout(t); t = setTimeout(() => setFilter("q", e.target.value.trim()), 300); };
    $("#f_rule").onchange = e => setFilter("rule", e.target.value.trim().toUpperCase());
    $("#f_rule").onkeydown = e => { if (e.key === "Enter") setFilter("rule", e.target.value.trim().toUpperCase()); };
    $("#f_clear").onclick = () => { setQuery(Object.fromEntries([...FILTERS, "page", "y", "sort", "dir"].map(k => [k, null]))); refreshFromUrl(); };
    $("#f_refresh").onclick = async () => { await load(qs(), {force: true}); renderTable(); };
    $("#convTable").addEventListener("click", e => {
      const s = e.target.closest("button.sort"); if (s) { sortBy(s.dataset.sort); return; }
      const tr = e.target.closest("tr[data-id]"); if (tr && !e.target.closest("a")) openRow(tr.dataset.id);
    });
    $("#convTable").addEventListener("keydown", e => {
      const tr = e.target.closest("tr[data-id]");
      if (!tr) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openRow(tr.dataset.id); }
      if (e.key === "ArrowDown") { e.preventDefault(); tr.nextElementSibling?.focus(); }
      if (e.key === "ArrowUp") { e.preventDefault(); tr.previousElementSibling?.focus(); }
    });
    let st = null;
    main().addEventListener("scroll", () => {
      if (currentPage !== "conversions") return;
      clearTimeout(st);
      st = setTimeout(() => setQuery({y: main().scrollTop > 0 ? Math.round(main().scrollTop) : null}), 150);
    });
  });

  Pages.conversions = {enter, leave};
  return {
    setFilter, goPage, setPageSize, gotoLine, drawer,
    setDiffView(v) { diffView = v; Prefs.set("diffView", v); drawer.refresh({}); },
    expandDiff() { diffAll = true; drawer.refresh({}); },
    toggleFix(i) { fix.open = fix.open === i ? null : i; drawer.refresh({}); },
    pickFix(i, n) { fix.pick[i] = n; delete fix.msg[i]; drawer.refresh({}); },
    editFix(i, v) { fix.edit[i] = v; },
    approveFix, revokeFix, applyFixes,
  };
})();
