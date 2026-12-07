/* Runs (/runs) and Test (/test). Runs starts conversions (convert / assess); Test checks content that is
   already converted (mode "test": nothing is changed, anything a rule would still change is reported).
   Both upload a repository .zip, individual files or a folder, or take an SCM branch. The form and the
   run details open in the page's side drawer: ?new=1 and ?job=<id>. */
"use strict";

let connectors = [], settings = null;

function makeRunsPage(cfg) {
  const SCM = {github: "GitHub", bitbucket: "Bitbucket"};
  const PH = {bitbucket: "https://bitbucket.company.com/scm/proj/repo.git", github: "https://github.com/org/repo.git"};
  const RESULT = {CERTIFIED: "s-ok", INCOMPLETE: "s-warn", REVIEW: "s-review"};
  const STEPS = cfg.test
    ? ["Retrieving repository", "Analyzing", "Checking rules", "Validating", "Preparing results"]
    : ["Retrieving repository", "Analyzing", "Converting", "Validating", "Preparing results"];
  const STAGE_ALIAS = {Converting: STEPS[2]};
  const drawer = new Drawer(cfg.drawer);
  const q = sel => drawer.el.querySelector(sel);           // scoped: both pages' drawers share field ids
  const qa = sel => [...drawer.el.querySelectorAll(sel)];
  let jobs = [], poll = null, listPoll = null, chosen = null, byPush = false;

  const srcText = s => !s ? "" : s.type === "scm" ? `${SCM[s.scm] || s.scm}` : "Upload";

  async function loadJobs() {
    jobs = (await api("/api/jobs")).filter(cfg.filter);
    renderList();
    if (jobs.some(j => j.status === "running" || j.status === "queued")) {
      clearTimeout(listPoll); listPoll = setTimeout(() => currentPage === cfg.page && loadJobs(), 2000);
    }
  }

  function renderList() {
    const open = qs().get("job");
    $(cfg.table).innerHTML = jobs.length ? `<table class="grid-table" aria-label="${esc(cfg.listLabel)}"><thead><tr>
        <th scope="col">Repository</th><th scope="col">LOB</th><th scope="col">Source</th><th scope="col">Branch</th><th scope="col">Mode</th>
        <th scope="col">Status</th><th scope="col">${cfg.test ? "Result" : "Certificate"}</th><th scope="col">Started</th><th scope="col">Duration</th></tr></thead>
      <tbody>${jobs.map(j => `<tr tabindex="0" data-job="${esc(j.id)}" class="${j.id === open ? "sel" : ""}">
        <td><b>${esc(j.name)}</b><div class="sub"><code>${esc(j.id)}</code></div></td><td>${esc(j.source?.lob || "UNASSIGNED")}</td>
        <td>${esc(srcText(j.source))}${j.source?.type === "upload" && j.source?.filename ? `<div class="sub">${esc(j.source.filename)}</div>` : ""}</td>
        <td>${esc(j.source?.branch || "(upload)")}</td><td>${esc(j.mode)}</td>
        <td><span class="pill s-${esc(j.status)}">${esc(j.status)}</span></td>
        <td>${j.summary?.result ? `<span class="pill ${RESULT[j.summary.result] || ""}">${esc(cfg.test ? testResult(j.summary) : j.summary.result)}</span>` : "–"}</td>
        <td class="nowrap sub">${fmtTime(j.created)}</td><td class="sub">${j.summary?.duration_sec != null ? j.summary.duration_sec + "s" : "–"}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${cfg.empty}</div>`;
  }
  const testResult = s => s.result === "CERTIFIED" ? "PASSED" : s.result === "INCOMPLETE" ? "INCOMPLETE (not everything could be checked)" : "NEEDS WORK";

  async function enter(p) {
    await Promise.all([loadJobs(), loadConnectors().catch(() => {})]);
    if (p.get("new")) openNew();
    else if (p.get("job")) openJob(p.get("job"));
    else if (drawer.isOpen) { stopPoll(); drawer.close(); }
  }
  function leave() { stopPoll(); clearTimeout(listPoll); if (drawer.isOpen) drawer.close(); }
  const stopPoll = () => { clearInterval(poll); poll = null; };

  function requestClose() {
    stopPoll();
    if (byPush) { byPush = false; history.back(); }
    else { setQuery({job: null, new: null}); drawer.close(); }
  }
  function pushOpen(changes) {
    const had = qs().get("job") || qs().get("new");
    setQuery({job: null, new: null, ...changes}, {push: !had});
    if (!had) byPush = true;
  }

  /* ---------------- new run form ---------------- */
  function openNew(from) {
    stopPoll();
    drawer.open({
      title: cfg.formTitle, subtitle: cfg.formSub,
      render: () => formHtml(), afterRender: wireForm, onRequestClose: requestClose,
      returnFocus: () => from || $(cfg.newBtn),
      initialFocus: () => q("input[name=src]:checked"),
    });
  }

  function formHtml() {
    const modes = cfg.modes.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("");
    return `<div class="form">
      <fieldset class="seg" id="srcSeg"><legend class="sr">Source</legend>
        <label class="on"><input type="radio" name="src" value="upload" checked><span>Upload<small>A .zip, individual files or a folder</small></span></label>
        <label><input type="radio" name="src" value="scm"><span>SCM repository<small>${cfg.test ? "e.g. an aap216/&lt;branch&gt; branch" : "Repository URL and branch"}</small></span></label>
      </fieldset>
      <div id="srcUp"><div class="drop" id="drop" tabindex="0" role="button" aria-describedby="fname">
          <b>Drop a .zip, files or a folder here</b><small id="fname">or select to browse</small></div>
        <div class="row up-pick"><button class="btn ghost" type="button" id="pickFiles">Select files or .zip…</button>
          <button class="btn ghost" type="button" id="pickDir">Select folder…</button>
          <button class="btn ghost hidden" type="button" id="clearUp">Clear</button></div>
        <input type="file" id="file" multiple hidden aria-label="Files or a .zip">
        <input type="file" id="dir" webkitdirectory multiple hidden aria-label="Folder">
        <div id="upList" class="up-list sub"></div>
        <div id="nameBox" class="hidden"><label class="f" for="repoName">Repository name</label>
          <input class="t" id="repoName" maxlength="64" placeholder="Taken from the folder name when empty"></div>
      </div>
      <div id="srcScm" class="hidden">
        <label class="f" for="scmType">SCM</label>
        <select id="scmType"><option value="bitbucket">Bitbucket</option><option value="github">GitHub</option></select>
        <label class="f" for="conn">Connector</label><select id="conn"></select><div class="hint" id="connHint"></div>
        <label class="f" for="repoUrl">Repository URL</label><input class="t" id="repoUrl" placeholder="${PH.bitbucket}">
        <label class="f" for="branch">Branch</label>
        <div class="inline"><input class="t" id="branch" list="branchList-${cfg.drawer}" placeholder="${cfg.test ? "e.g. aap216/main" : "e.g. main or develop"}"><button class="btn ghost" id="loadBr" type="button">Load branches</button></div>
        <datalist id="branchList-${cfg.drawer}"></datalist><div class="hint" id="brHint"></div>
      </div>
      <label class="f" for="lob">Line of business (LOB)</label><input class="t" id="lob" maxlength="64" placeholder="e.g. Retail Banking (optional)">
      ${cfg.modes.length > 1 ? `<label class="f" for="mode">Mode</label><select id="mode">${modes}</select>` : `<input type="hidden" id="mode" value="${cfg.modes[0][0]}">`}
      ${cfg.test ? `<div class="note">Checks run on the files exactly as uploaded: every 2.16 rule (anything a rule would still change is reported as <b>not yet converted</b>), equivalence, and, when enabled in Settings, syntax-check, ansible-lint and module/argument resolution. Nothing is changed and nothing is run against hosts.</div>` : ""}
      <button class="btn primary wide" id="start" disabled>${cfg.startLabel}</button>
      <div id="startErr"></div></div>`;
  }

  const srcMode = () => q('input[name="src"]:checked')?.value || "upload";
  function wireForm() {
    chosen = null;
    qa('input[name="src"]').forEach(r => r.onchange = () => {
      qa("#srcSeg label").forEach(l => l.classList.toggle("on", l.querySelector("input").checked));
      const scm = srcMode() === "scm";
      q("#srcUp").classList.toggle("hidden", scm); q("#srcScm").classList.toggle("hidden", !scm);
      note(q("#startErr")); validate();
    });
    const drop = q("#drop"), input = q("#file"), dir = q("#dir");
    drop.onclick = () => input.click();
    drop.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } };
    drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
    drop.ondragleave = () => drop.classList.remove("over");
    drop.ondrop = async e => {
      e.preventDefault(); drop.classList.remove("over");
      try { choose(await droppedFiles(e.dataTransfer)); } catch (err) { note(q("#startErr"), "err", err.message); }
    };
    q("#pickFiles").onclick = () => input.click();
    q("#pickDir").onclick = () => dir.click();
    q("#clearUp").onclick = () => { chosen = null; input.value = dir.value = ""; showChosen(); validate(); };
    input.onchange = () => choose([...input.files].map(f => ({file: f, path: f.name})));
    dir.onchange = () => choose([...dir.files].map(f => ({file: f, path: f.webkitRelativePath || f.name})));
    q("#scmType").onchange = () => { fillConnSelect(); q(`#branchList-${cfg.drawer}`).innerHTML = ""; q("#brHint").textContent = ""; validate(); };
    ["#conn", "#repoUrl", "#branch"].forEach(s => q(s).oninput = q(s).onchange = validate);
    q("#loadBr").onclick = loadBranches;
    q("#start").onclick = start;
    fillConnSelect();
  }

  /* Files of a drop, folders included (read recursively), as [{file, path}]. */
  async function droppedFiles(dt) {
    const entries = [...(dt.items || [])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (!entries.length) return [...dt.files].map(f => ({file: f, path: f.name}));
    const out = [];
    const walk = async (entry, prefix) => {
      if (entry.isFile) {
        const file = await new Promise((res, rej) => entry.file(res, rej));
        out.push({file, path: prefix + entry.name});
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        for (;;) {
          const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
          if (!batch.length) break;
          for (const child of batch) await walk(child, `${prefix}${entry.name}/`);
        }
      }
    };
    for (const e of entries) await walk(e, "");
    return out;
  }

  function choose(list) {
    note(q("#startErr"));
    if (!list || !list.length) return;
    const zips = list.filter(x => x.file.name.toLowerCase().endsWith(".zip"));
    if (zips.length && list.length > 1) { note(q("#startErr"), "err", "Select one .zip, or individual files, not both."); return; }
    chosen = list; showChosen(); validate();
  }
  function showChosen() {
    const has = !!(chosen && chosen.length), zip = has && chosen.length === 1 && chosen[0].file.name.toLowerCase().endsWith(".zip");
    const mb = has ? chosen.reduce((a, x) => a + x.file.size, 0) / 1048576 : 0;
    q("#fname").textContent = !has ? "or select to browse" : zip ? `${chosen[0].file.name} · ${mb.toFixed(1)} MB`
      : `${chosen.length} file${chosen.length > 1 ? "s" : ""} · ${mb.toFixed(1)} MB`;
    q("#clearUp").classList.toggle("hidden", !has);
    q("#nameBox").classList.toggle("hidden", !has || zip);
    const shown = has && !zip ? chosen.slice(0, 8) : [];
    q("#upList").innerHTML = shown.map(x => `<div><code>${esc(x.path)}</code></div>`).join("") +
      (has && !zip && chosen.length > 8 ? `<div>… and ${chosen.length - 8} more</div>` : "");
  }

  function fillConnSelect() {
    if (!drawer.isOpen || !q("#conn")) return;
    const t = q("#scmType").value, list = connectors.filter(c => c.scm === t);
    q("#conn").innerHTML = list.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("") || `<option value="">No ${SCM[t]} connector</option>`;
    q("#conn").disabled = !list.length;
    q("#connHint").innerHTML = list.length ? "" : `Add a ${SCM[t]} connector in <a href="/settings" data-link>Settings</a>.`;
    q("#repoUrl").placeholder = PH[t];
  }
  function validate() {
    const ok = srcMode() === "upload" ? !!(chosen && chosen.length) : !!(q("#conn").value && q("#repoUrl").value.trim() && q("#branch").value.trim());
    q("#start").disabled = !ok;
  }
  async function loadBranches() {
    if (!q("#conn").value || !q("#repoUrl").value.trim()) { q("#brHint").textContent = "Select a connector and enter the repository URL first."; return; }
    q("#loadBr").disabled = true; q("#brHint").textContent = "Loading branches…";
    try {
      const r = await api("/api/scm/branches", {json: {connector_id: q("#conn").value, repo_url: q("#repoUrl").value.trim()}});
      q(`#branchList-${cfg.drawer}`).innerHTML = r.branches.map(b => `<option value="${esc(b)}">`).join("");
      const pref = cfg.test ? r.branches.find(b => b.startsWith("aap216/")) : null;
      if (!q("#branch").value && r.branches.length) q("#branch").value = pref || r.branches[0];
      q("#brHint").textContent = `${r.branches.length} branches found. Default: ${r.branches[0] || "–"}`; validate();
    } catch (e) { q("#brHint").innerHTML = `<span class="err-text">${esc(e.message)}</span>`; }
    q("#loadBr").disabled = false;
  }
  async function start() {
    note(q("#startErr")); q("#start").disabled = true; q("#start").textContent = srcMode() === "upload" ? "Uploading…" : "Starting…";
    try {
      let j;
      const lob = q("#lob").value.trim(), mode = q("#mode").value;
      if (srcMode() === "upload") {
        const fd = new FormData();
        const zip = chosen.length === 1 && chosen[0].file.name.toLowerCase().endsWith(".zip");
        if (zip) fd.append("file", chosen[0].file);
        else {
          chosen.forEach(x => { fd.append("files", x.file, x.file.name); fd.append("paths", x.path); });
          fd.append("name", q("#repoName").value.trim());
        }
        fd.append("mode", mode); fd.append("lob", lob);
        j = await api("/api/jobs/upload", {method: "POST", body: fd});
      } else {
        j = await api("/api/jobs/scm", {json: {connector_id: q("#conn").value, repo_url: q("#repoUrl").value.trim(), branch: q("#branch").value.trim(), mode, lob}});
      }
      setQuery({new: null, job: j.id});
      await loadJobs();
      openJob(j.id);
    } catch (e) {
      note(q("#startErr"), "err", e.message);
      q("#start").textContent = cfg.startLabel; validate();
    }
  }

  /* ---------------- run details ---------------- */
  let shownJob = null;
  async function openJob(id) {
    $$(`${cfg.table} tr.sel`).forEach(t => t.classList.remove("sel"));
    $$(`${cfg.table} tr[data-job]`).find(t => t.dataset.job === id)?.classList.add("sel");
    let j;
    try { j = await api(`/api/jobs/${encodeURIComponent(id)}`); } catch (e) { j = {id, name: id, error: e.message, status: "missing", source: {}, summary: {}}; }
    shownJob = j;
    const opts = {
      title: j.name, subtitle: jobSub(j), render: () => jobHtml(shownJob), onRequestClose: requestClose,
      returnFocus: () => $$(`${cfg.table} tr[data-job]`).find(t => t.dataset.job === id) || $(cfg.newBtn),
    };
    if (drawer.isOpen && drawer.opts?.jobId === id) drawer.refresh({subtitle: jobSub(j)});
    else drawer.open({...opts, jobId: id});
    stopPoll();
    if (j.status === "running" || j.status === "queued") {
      poll = setInterval(async () => {
        if (!drawer.isOpen || qs().get("job") !== id) { stopPoll(); return; }
        try { shownJob = await api(`/api/jobs/${encodeURIComponent(id)}`); } catch (e) { stopPoll(); return; }
        drawer.refresh({subtitle: jobSub(shownJob)});
        if (shownJob.status !== "running" && shownJob.status !== "queued") { stopPoll(); loadJobs(); }
      }, 1500);
    }
  }
  function jobSub(j) {
    const s = j.source || {};
    return `<span class="pill s-${esc(j.status)}">${esc(String(j.status).toUpperCase())}</span><span class="dot">·</span>
      ${s.type === "scm" ? `${esc(SCM[s.scm] || s.scm)} · ${esc(s.repo_url)} · branch <b>${esc(s.branch)}</b>${s.commit ? ` @ <code>${esc(s.commit.slice(0, 10))}</code>` : ""}` : `Upload · ${esc(s.filename || "")}`}
      <span class="dot">·</span>LOB ${esc(s.lob || "UNASSIGNED")}`;
  }
  const CAT_LABEL = {blocking: "Blocking", migration: "Migration", environment: "Not checked (server)", "best-practice": "Best practice"};
  /** One verification check: what it proves, each step, and the problems grouped by category and rule. */
  function checkCard(c, reportUrl) {
    const counts = c.counts || {}, total = Object.values(counts).reduce((a, b) => a + b, 0);
    let h = `<div class="check-card ck-${esc(c.status)}-card"><div class="cc-h">${checkBadge(c.status)} <b>${esc(c.title || c.name)}</b><span class="cc-id">${esc(c.name)}</span></div>`;
    if (c.description) h += `<div class="cc-d">${esc(c.description)}</div>`;
    h += `<div class="cc-s">${esc(c.summary)}</div>`;
    if ((c.parts || []).length) h += `<div class="cc-parts">${c.parts.map(p => `<div class="cc-part">${checkBadge(p.status)}<span class="cc-pl">${esc(p.label)}</span><span class="sub">${esc(p.summary)}</span></div>`).join("")}</div>`;
    if (total) {
      h += `<div class="cc-cats">${Object.keys(CAT_LABEL).map(k => `<span class="cat-chip cat-${k}${counts[k] ? "" : " zero"}">${CAT_LABEL[k]} <b>${esc(counts[k] || 0)}</b></span>`).join("")}</div>`;
      const top = c.top_rules || [];
      if (top.length) {
        h += `<table class="cc-rules"><thead><tr><th>Most frequent</th><th>Category</th><th class="num">Findings</th><th class="num">Files</th></tr></thead><tbody>${top.map(r =>
          `<tr><td><code>${esc(r.rule)}</code></td><td><span class="cat-dot cat-${esc(r.category)}"></span>${esc(CAT_LABEL[r.category] || r.category)}</td><td class="num">${esc(r.count)}</td><td class="num">${esc(r.files)}</td></tr>`).join("")}</tbody></table>`;
        const more = (c.rule_total || top.length) - top.length;
        h += `<div class="sub">${more > 0 ? `${esc(more)} more rule(s). ` : ""}Every finding with its file and line is in the <a href="${reportUrl}" target="_blank" rel="noopener">report</a>, the Findings CSV, and on each file's Checks tab.</div>`;
      }
    }
    return h + `</div>`;
  }
  const MODE_NAME = {assess: "Assessment", test: "Test of converted content", convert: "Conversion"};
  function jobHtml(j) {
    if (j.error && j.status === "missing") return `<div class="note err">${esc(j.error)}</div>`;
    const s = j.summary || {}, sc = s.status_counts || {}, art = n => `/api/jobs/${encodeURIComponent(j.id)}/artifacts/${n}`;
    let h = `<div class="sub">${esc(MODE_NAME[j.mode] || j.mode)}${s.duration_sec != null ? ` · ${s.duration_sec}s` : ""} · started ${fmtTime(j.created)}</div>`;
    if (j.status !== "completed") {
      const cur = STEPS.indexOf(STAGE_ALIAS[j.stage] || j.stage);
      h += `<div class="steps">${STEPS.map((st, i) => `<div class="step ${j.status === "failed" ? "" : (i < cur ? "done" : i === cur ? "cur" : "")}"><div class="dot"></div>${st}</div>`).join("")}</div>`;
      if (j.status === "failed") h += `<div class="note err"><b>Run failed.</b> ${esc(j.error || "")}</div>`;
      else if (j.status === "queued") h += `<div class="hint">Waiting for a free worker…</div>`;
      return h;
    }
    const of = n => s.ansible_files ? `${n ?? 0}/${s.ansible_files}` : "–";
    const hasReady = s.ready_files !== undefined;  // older runs have no per-file readiness
    // Ready / Need a person / Fail a 2.16 check / Not checked are exclusive: together they are every Ansible file.
    const kpis = j.mode === "test"
      ? [["Ready for 2.16", hasReady ? of(s.ready_files) : "–", "Exact, nothing to review, and no blocking or migration finding from the 2.16 checks"],
         ["Exact (no extra changes)", of(s.certified), "Equal to the original plus the rule changes, compared as data. This alone does not mean ready."],
         ["Still need conversion", s.pending_files, `${s.pending_changes || 0} rule change(s) still pending`],
         ["Need a person", sc.review, "Findings (T2/T3) the rules could not convert with certainty"],
         ["Fail a 2.16 check", hasReady ? s.check_problem_files : "–", "Blocking or migration findings from syntax-check, ansible-lint or ansible-doc"],
         ["Not checked (server)", hasReady ? s.not_checked_files : "–", "A collection they use is not installed on the check server"]]
      : [["Rule changes", s.auto_changes, `${sc.converted || 0} file(s) converted`],
         ["Ready for 2.16", hasReady ? of(s.ready_files) : "–", "Exact, nothing to review, and no blocking or migration finding from the 2.16 checks"],
         ["Exact (no extra changes)", of(s.certified), "Equal to the original plus the rule changes, compared as data. This alone does not mean ready."],
         ["Need a person", sc.review, "Findings (T2/T3) the rules could not convert with certainty"],
         ["Fail a 2.16 check", hasReady ? s.check_problem_files : "–", "Blocking or migration findings from syntax-check, ansible-lint or ansible-doc"],
         ["Not checked (server)", hasReady ? s.not_checked_files : "–", "A collection they use is not installed on the check server"]];
    h += `<div class="kpis k3">${kpis.map(([l, v, t]) => `<div class="kpi" title="${esc(t)}"><div class="l">${l}</div><div class="v">${esc(v ?? 0)}</div><div class="kpi-t">${esc(t)}</div></div>`).join("")}</div>`;
    h += `<div class="row">${j.mode === "test" ? "Result" : "Certificate"} <span class="pill ${RESULT[s.result] || ""}">${esc(j.mode === "test" ? testResult(s) : s.result || "")}</span>
      <span class="grow"></span><a class="btn primary" href="/?job=${encodeURIComponent(j.id)}" data-link>Open files in Conversions →</a></div>`;
    if ((s.reasons || []).length) h += `<div class="why"><div class="why-h">Why this result</div><ul>${s.reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul></div>`;
    if ((s.approved_fixes || []).length) h += `<div class="note ok"><b>${s.approved_fixes.length} approved fix(es) applied</b> on top of the rule changes, and verified to be the only other changes:<ul>${s.approved_fixes.map(x => `<li><code>${esc(x)}</code></li>`).join("")}</ul></div>`;
    else if (s.approvals_offered) h += `<div class="note warn"><b>None of the ${esc(s.approvals_offered)} approved fix(es) could be applied</b>: the code they replace has changed. See the Findings tab of each file.</div>`;
    if ((sc.review || 0) > 0) h += `<div class="note">${esc(sc.review)} file(s) need a person. Open a file in Conversions, go to <b>Findings</b>, and use <b>Fix…</b> to choose or write a fix and approve it; then <b>Apply approved fixes</b>.</div>`;
    (s.checks || []).forEach(c => { h += checkCard(c, art("report.html")); });
    if (s.result === "INCOMPLETE") h += `<div class="note warn"><b>Nothing wrong was found, but not everything could be checked.</b> See <b>Why this result</b>: either the 2.16 load checks are off (Settings), or the check server is missing collections the content uses.</div>`;
    if (j.mode === "test") {
      h += s.pending_files
        ? `<div class="note warn"><b>${esc(s.pending_files)} file(s) are not fully converted.</b> Each pending change is listed as a finding (“Not yet converted: …”) on its line. Run a conversion to apply them, or fix them by hand.</div>`
        : `<div class="note ok"><b>No rule would change anything.</b> The content is converted for ansible-core 2.16 as far as the rules can tell.</div>`;
    } else {
      h += j.mode === "convert"
        ? `<div class="dlbar"><div class="txt"><b>Converted repository is ready.</b> The whole repository with every rule change applied
            (${esc(sc.converted || 0)} converted, ${esc(sc.review || 0)} need review). In files that need review, the certain changes are applied and the flagged code is left as it was for you to fix.</div>
            <a class="btn primary" href="${art("converted-repo.zip")}">${IC("download")}Download converted repository (.zip)</a></div>`
        : `<div class="note warn">Assessment mode reports findings only and produces no converted files. Start a new run in <b>Convert</b> mode to download the converted repository.</div>`;
    }
    h += `<div class="row" style="margin-top:12px"><a class="btn ghost" href="${art("report.html")}" target="_blank" rel="noopener">${j.mode === "test" ? "Test report" : "Certificate"} ↗</a>
      <a class="btn ghost" href="${art("certificate.json")}">${IC("download")}${j.mode === "test" ? "Report" : "Certificate"} JSON</a>${j.mode === "test" ? "" : `<a class="btn ghost" href="${art("migration.patch")}">${IC("download")}Patch</a>`}
      <a class="btn ghost" href="${art("findings.csv")}">${IC("download")}Findings CSV</a>
      <span class="grow"></span><button class="btn danger" type="button" data-del="${esc(j.id)}">Delete run</button></div>`;
    if ((s.collections_required || []).length) h += `<div class="sub" style="margin-top:12px"><b>Collections required in the target environment:</b> ${s.collections_required.map(c => `<code>${esc(c)}</code>`).join(" ")}</div>`;
    return h;
  }

  async function remove(id) {
    if (!confirm("Delete this run and its results? This cannot be undone.")) return;
    await api(`/api/jobs/${encodeURIComponent(id)}`, {method: "DELETE"});
    byPush = false; setQuery({job: null}); stopPoll(); drawer.close(); loadJobs();
  }

  document.addEventListener("DOMContentLoaded", () => {
    $(cfg.newBtn).onclick = e => { pushOpen({new: "1"}); openNew(e.currentTarget); };
    $(cfg.table).addEventListener("click", e => {
      const tr = e.target.closest("tr[data-job]"); if (!tr) return;
      if (qs().get("job") === tr.dataset.job) return;
      pushOpen({job: tr.dataset.job}); openJob(tr.dataset.job);
    });
    $(cfg.table).addEventListener("keydown", e => {
      const tr = e.target.closest("tr[data-job]");
      if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); tr.click(); }
    });
    drawer.el.addEventListener("click", e => { const b = e.target.closest("[data-del]"); if (b) remove(b.dataset.del); });
  });

  Pages[cfg.page] = {enter, leave};
  return {remove, fillConnSelect, drawer};
}

const Runs = makeRunsPage({
  page: "runs", drawer: "run", table: "#runTable", newBtn: "#runNew", listLabel: "Runs",
  filter: j => j.mode !== "test",
  modes: [["convert", "Convert: produce the converted repository"], ["assess", "Assess: inventory and findings only"]],
  formTitle: "New conversion",
  formSub: "Convert a repository to ansible-core 2.16 and certify it. Nothing is run against hosts.",
  startLabel: "Start conversion",
  empty: "No runs yet. Select <b>New conversion</b> to convert a repository.",
});

const Tests = makeRunsPage({
  page: "test", drawer: "test", table: "#testTable", newBtn: "#testNew", listLabel: "Test runs", test: true,
  filter: j => j.mode === "test",
  modes: [["test", "Test converted content"]],
  formTitle: "Test converted content",
  formSub: "Check files or a repository that should already be converted for ansible-core 2.16. Nothing is changed.",
  startLabel: "Start test",
  empty: "No tests yet. Select <b>New test</b> and upload converted files, a folder, a .zip, or pick an aap216/&lt;branch&gt; branch.",
});

async function loadConnectors() {
  connectors = await api("/api/connectors");
  Runs.fillConnSelect(); Tests.fillConnSelect();
  if (typeof renderConnList === "function") renderConnList();
}
