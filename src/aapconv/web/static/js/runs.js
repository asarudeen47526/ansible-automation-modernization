/* Runs (/runs): start a conversion (ZIP upload or SCM branch) and follow each run. The form and the run
   details open in the shared side drawer: ?new=1 and ?job=<id>. */
"use strict";

let connectors = [], settings = null;

const Runs = (() => {
  const SCM = {github: "GitHub", bitbucket: "Bitbucket"};
  const STEPS = ["Retrieving repository", "Analyzing", "Converting", "Validating", "Preparing results"];
  const PH = {bitbucket: "https://bitbucket.company.com/scm/proj/repo.git", github: "https://github.com/org/repo.git"};
  const RESULT = {CERTIFIED: "s-ok", INCOMPLETE: "s-warn", REVIEW: "s-review"};
  const drawer = new Drawer("run");
  let jobs = [], poll = null, listPoll = null, chosen = null, byPush = false;

  const srcText = s => !s ? "" : s.type === "scm" ? `${SCM[s.scm] || s.scm}` : "ZIP upload";

  async function loadJobs() {
    jobs = await api("/api/jobs");
    renderList();
    if (jobs.some(j => j.status === "running" || j.status === "queued")) {
      clearTimeout(listPoll); listPoll = setTimeout(() => currentPage === "runs" && loadJobs(), 2000);
    }
  }

  function renderList() {
    const open = qs().get("job");
    $("#runTable").innerHTML = jobs.length ? `<table class="grid-table" aria-label="Runs"><thead><tr>
        <th scope="col">Repository</th><th scope="col">LOB</th><th scope="col">Source</th><th scope="col">Branch</th><th scope="col">Mode</th>
        <th scope="col">Status</th><th scope="col">Certificate</th><th scope="col">Started</th><th scope="col">Duration</th></tr></thead>
      <tbody>${jobs.map(j => `<tr tabindex="0" data-job="${esc(j.id)}" class="${j.id === open ? "sel" : ""}">
        <td><b>${esc(j.name)}</b><div class="sub"><code>${esc(j.id)}</code></div></td><td>${esc(j.source?.lob || "UNASSIGNED")}</td>
        <td>${esc(srcText(j.source))}</td><td>${esc(j.source?.branch || "(upload)")}</td><td>${esc(j.mode)}</td>
        <td><span class="pill s-${esc(j.status)}">${esc(j.status)}</span></td>
        <td>${j.summary?.result ? `<span class="pill ${RESULT[j.summary.result] || ""}">${esc(j.summary.result)}</span>` : "–"}</td>
        <td class="nowrap sub">${fmtTime(j.created)}</td><td class="sub">${j.summary?.duration_sec != null ? j.summary.duration_sec + "s" : "–"}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">No runs yet. Select <b>New conversion</b> to convert a repository.</div>`;
  }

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

  /* ---------------- new conversion form ---------------- */
  function openNew(from) {
    stopPoll();
    drawer.open({
      title: "New conversion",
      subtitle: "Convert a repository to ansible-core 2.16 and certify it. Nothing is run against hosts.",
      render: () => formHtml(),
      afterRender: wireForm,
      onRequestClose: requestClose,
      returnFocus: () => from || $("#runNew"),
      initialFocus: () => $("#drawer-run input[name=src]:checked"),
    });
  }

  function formHtml() {
    return `<div class="form">
      <fieldset class="seg" id="srcSeg"><legend class="sr">Source</legend>
        <label class="on"><input type="radio" name="src" value="zip" checked><span>Upload ZIP<small>Repository archive from your machine</small></span></label>
        <label><input type="radio" name="src" value="scm"><span>SCM repository<small>Repository URL and branch</small></span></label>
      </fieldset>
      <div id="srcZip"><div class="drop" id="drop" tabindex="0" role="button" aria-describedby="fname"><b>Drop a repository .zip here</b><small id="fname">or select to browse</small>
        <input type="file" id="file" accept=".zip" hidden></div></div>
      <div id="srcScm" class="hidden">
        <label class="f" for="scmType">SCM</label>
        <select id="scmType"><option value="bitbucket">Bitbucket</option><option value="github">GitHub</option></select>
        <label class="f" for="conn">Connector</label><select id="conn"></select><div class="hint" id="connHint"></div>
        <label class="f" for="repoUrl">Repository URL</label><input class="t" id="repoUrl" placeholder="${PH.bitbucket}">
        <label class="f" for="branch">Branch</label>
        <div class="inline"><input class="t" id="branch" list="branchList" placeholder="e.g. main or develop"><button class="btn ghost" id="loadBr" type="button">Load branches</button></div>
        <datalist id="branchList"></datalist><div class="hint" id="brHint"></div>
      </div>
      <label class="f" for="lob">Line of business (LOB)</label><input class="t" id="lob" maxlength="64" placeholder="e.g. Retail Banking (optional)">
      <label class="f" for="mode">Mode</label>
      <select id="mode"><option value="convert">Convert: produce the converted repository</option><option value="assess">Assess: inventory and findings only</option></select>
      <button class="btn primary wide" id="start" disabled>Start conversion</button>
      <div id="startErr"></div></div>`;
  }

  const srcMode = () => $('#drawer-run input[name="src"]:checked')?.value || "zip";
  function wireForm() {
    chosen = null;
    $$('#drawer-run input[name="src"]').forEach(r => r.onchange = () => {
      $$("#srcSeg label").forEach(l => l.classList.toggle("on", l.querySelector("input").checked));
      const scm = srcMode() === "scm";
      $("#srcZip").classList.toggle("hidden", scm); $("#srcScm").classList.toggle("hidden", !scm);
      note("#startErr"); validate();
    });
    const drop = $("#drop"), input = $("#file");
    drop.onclick = () => input.click();
    drop.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } };
    drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
    drop.ondragleave = () => drop.classList.remove("over");
    drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); choose(e.dataTransfer.files[0]); };
    input.onchange = () => choose(input.files[0]);
    $("#scmType").onchange = () => { fillConnSelect(); $("#branchList").innerHTML = ""; $("#brHint").textContent = ""; validate(); };
    ["#conn", "#repoUrl", "#branch"].forEach(s => $(s).oninput = $(s).onchange = validate);
    $("#loadBr").onclick = loadBranches;
    $("#start").onclick = start;
    fillConnSelect();
  }
  function choose(f) {
    if (!f) return;
    if (!f.name.toLowerCase().endsWith(".zip")) { note("#startErr", "err", "Select a .zip file."); return; }
    chosen = f; $("#fname").textContent = `${f.name} · ${(f.size / 1048576).toFixed(1)} MB`; validate();
  }
  function fillConnSelect() {
    if (!$("#conn")) return;
    const t = $("#scmType").value, list = connectors.filter(c => c.scm === t);
    $("#conn").innerHTML = list.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("") || `<option value="">No ${SCM[t]} connector</option>`;
    $("#conn").disabled = !list.length;
    $("#connHint").innerHTML = list.length ? "" : `Add a ${SCM[t]} connector in <a href="/settings" data-link>Settings</a>.`;
    $("#repoUrl").placeholder = PH[t];
  }
  function validate() {
    const ok = srcMode() === "zip" ? !!chosen : !!($("#conn").value && $("#repoUrl").value.trim() && $("#branch").value.trim());
    $("#start").disabled = !ok;
  }
  async function loadBranches() {
    if (!$("#conn").value || !$("#repoUrl").value.trim()) { $("#brHint").textContent = "Select a connector and enter the repository URL first."; return; }
    $("#loadBr").disabled = true; $("#brHint").textContent = "Loading branches…";
    try {
      const r = await api("/api/scm/branches", {json: {connector_id: $("#conn").value, repo_url: $("#repoUrl").value.trim()}});
      $("#branchList").innerHTML = r.branches.map(b => `<option value="${esc(b)}">`).join("");
      if (!$("#branch").value && r.branches.length) $("#branch").value = r.branches[0];
      $("#brHint").textContent = `${r.branches.length} branches found. Default: ${r.branches[0] || "–"}`; validate();
    } catch (e) { $("#brHint").innerHTML = `<span class="err-text">${esc(e.message)}</span>`; }
    $("#loadBr").disabled = false;
  }
  async function start() {
    note("#startErr"); $("#start").disabled = true; $("#start").textContent = srcMode() === "zip" ? "Uploading…" : "Starting…";
    try {
      let j;
      const lob = $("#lob").value.trim();
      if (srcMode() === "zip") {
        const fd = new FormData(); fd.append("file", chosen); fd.append("mode", $("#mode").value); fd.append("lob", lob);
        j = await api("/api/jobs/upload", {method: "POST", body: fd});
      } else {
        j = await api("/api/jobs/scm", {json: {connector_id: $("#conn").value, repo_url: $("#repoUrl").value.trim(), branch: $("#branch").value.trim(), mode: $("#mode").value, lob}});
      }
      setQuery({new: null, job: j.id});
      await loadJobs();
      openJob(j.id);
    } catch (e) {
      note("#startErr", "err", e.message);
      $("#start").textContent = "Start conversion"; validate();
    }
  }

  /* ---------------- run details ---------------- */
  let shownJob = null;
  async function openJob(id) {
    $$("#runTable tr.sel").forEach(t => t.classList.remove("sel"));
    $$("#runTable tr[data-job]").find(t => t.dataset.job === id)?.classList.add("sel");
    let j;
    try { j = await api(`/api/jobs/${encodeURIComponent(id)}`); } catch (e) { j = {id, name: id, error: e.message, status: "missing", source: {}, summary: {}}; }
    shownJob = j;
    const opts = {
      title: j.name, subtitle: jobSub(j), render: () => jobHtml(shownJob), onRequestClose: requestClose,
      returnFocus: () => $$("#runTable tr[data-job]").find(t => t.dataset.job === id) || $("#runNew"),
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
      ${s.type === "scm" ? `${esc(SCM[s.scm] || s.scm)} · ${esc(s.repo_url)} · branch <b>${esc(s.branch)}</b>${s.commit ? ` @ <code>${esc(s.commit.slice(0, 10))}</code>` : ""}` : `ZIP upload · ${esc(s.filename || "")}`}
      <span class="dot">·</span>LOB ${esc(s.lob || "UNASSIGNED")}`;
  }
  function jobHtml(j) {
    if (j.error && j.status === "missing") return `<div class="note err">${esc(j.error)}</div>`;
    const s = j.summary || {}, sc = s.status_counts || {}, art = n => `/api/jobs/${encodeURIComponent(j.id)}/artifacts/${n}`;
    let h = `<div class="sub">${esc(j.mode === "assess" ? "Assessment" : "Conversion")}${s.duration_sec != null ? ` · ${s.duration_sec}s` : ""} · started ${fmtTime(j.created)}</div>`;
    if (j.status !== "completed") {
      const cur = STEPS.indexOf(j.stage);
      h += `<div class="steps">${STEPS.map((st, i) => `<div class="step ${j.status === "failed" ? "" : (i < cur ? "done" : i === cur ? "cur" : "")}"><div class="dot"></div>${st}</div>`).join("")}</div>`;
      if (j.status === "failed") h += `<div class="note err"><b>Run failed.</b> ${esc(j.error || "")}</div>`;
      else if (j.status === "queued") h += `<div class="hint">Waiting for a free worker…</div>`;
      return h;
    }
    const val = s.ansible_files ? `${s.certified}/${s.ansible_files}` : "–";
    h += `<div class="kpis k3">${[["Ansible files", s.ansible_files], ["Rule changes", s.auto_changes], ["Certified", val], ["Converted", sc.converted], ["Needs review", sc.review], ["Failed", sc.failed]]
      .map(([l, v]) => `<div class="kpi"><div class="l">${l}</div><div class="v">${esc(v ?? 0)}</div></div>`).join("")}</div>`;
    h += `<div class="row">Certificate <span class="pill ${RESULT[s.result] || ""}">${esc(s.result || "")}</span>
      <span class="grow"></span><a class="btn primary" href="/?job=${encodeURIComponent(j.id)}" data-link>Open files in Conversions →</a></div>`;
    (s.checks || []).forEach(c => { h += `<div class="check-line">${checkBadge(c.status)} <b>${esc(c.name)}</b> <span class="sub">${esc(c.summary)}</span></div>`; });
    if (s.result === "INCOMPLETE") h += `<div class="note warn"><b>Static equivalence passed, but some checks were not run.</b> Enable the 2.16 load checks in Settings (needs ansible-core 2.16 and ansible-lint on this server).</div>`;
    h += j.mode === "convert"
      ? `<div class="dlbar"><div class="txt"><b>Converted repository is ready.</b> The whole repository with every rule change applied
          (${esc(sc.converted || 0)} converted, ${esc(sc.review || 0)} need review). In files that need review, the certain changes are applied and the flagged code is left as it was for you to fix.</div>
          <a class="btn primary" href="${art("converted-repo.zip")}">⬇ Download converted repository (.zip)</a></div>`
      : `<div class="note warn">Assessment mode reports findings only and produces no converted files. Start a new run in <b>Convert</b> mode to download the converted repository.</div>`;
    h += `<div class="row" style="margin-top:12px"><a class="btn ghost" href="${art("report.html")}" target="_blank" rel="noopener">Certificate ↗</a>
      <a class="btn ghost" href="${art("certificate.json")}">⬇ Certificate JSON</a><a class="btn ghost" href="${art("migration.patch")}">⬇ Patch</a>
      <a class="btn ghost" href="${art("findings.csv")}">⬇ Ledger CSV</a>
      <span class="grow"></span><button class="btn danger" onclick="Runs.remove('${esc(j.id)}')">Delete run</button></div>`;
    if ((s.collections_required || []).length) h += `<div class="sub" style="margin-top:12px"><b>Collections required in the target environment:</b> ${s.collections_required.map(c => `<code>${esc(c)}</code>`).join(" ")}</div>`;
    return h;
  }

  async function remove(id) {
    if (!confirm("Delete this run and its results? This cannot be undone.")) return;
    await api(`/api/jobs/${encodeURIComponent(id)}`, {method: "DELETE"});
    byPush = false; setQuery({job: null}); stopPoll(); drawer.close(); loadJobs();
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("#runNew").onclick = e => { pushOpen({new: "1"}); openNew(e.currentTarget); };
    $("#runTable").addEventListener("click", e => {
      const tr = e.target.closest("tr[data-job]"); if (!tr) return;
      if (qs().get("job") === tr.dataset.job) return;
      pushOpen({job: tr.dataset.job}); openJob(tr.dataset.job);
    });
    $("#runTable").addEventListener("keydown", e => {
      const tr = e.target.closest("tr[data-job]");
      if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); tr.click(); }
    });
  });

  Pages.runs = {enter, leave};
  return {remove, fillConnSelect, drawer};
})();

async function loadConnectors() {
  connectors = await api("/api/connectors");
  Runs.fillConnSelect();
  if (typeof renderConnList === "function") renderConnList();
}
