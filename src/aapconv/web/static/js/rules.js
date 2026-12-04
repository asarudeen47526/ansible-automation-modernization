/* Rules & examples (/rules): every engine rule in run order, the catalogue entries it implements, and its
   tested playbook examples. ?id=<rule> selects a rule. */
"use strict";

(() => {
  let RULES = null, CAT = {}, PLATFORM = {}, ruleSel = null, exSel = 0;
  const OUT = {fix: "Before → after", review: "Review", noop: "No change"};

  async function enter(p) {
    if (!RULES) {
      try {
        const d = await api("/api/rules");
        RULES = d.rules; PLATFORM = d.platform; d.catalogue.forEach(e => { CAT[e.id] = e; });
        const fixes = RULES.filter(r => r.examples.some(x => x.outcome === "fix")).length;
        const byRule = new Set(RULES.flatMap(r => r.covers)).size, exs = RULES.reduce((n, r) => n + r.examples.length, 0);
        $("#ruleKpis").innerHTML = [["Rules", RULES.length], ["With auto-fixes", fixes], ["Catalogue entries", d.catalogue.length],
          ["Covered by rules", byRule], ["Platform checklist", Object.keys(PLATFORM).filter(k => !RULES.some(r => r.covers.includes(k))).length], ["Tested examples", exs]]
          .map(([l, v]) => `<div class="kpi"><div class="l">${l}</div><div class="v">${v}</div></div>`).join("");
      } catch (e) { $("#ruleDetail").innerHTML = `<div class="note err">${esc(e.message)}</div>`; return; }
    }
    const want = p.get("id");
    ruleSel = want && (RULES.some(r => r.id === want) || want === "__platform") ? want : (ruleSel || (RULES.find(r => r.id === "R1") || RULES[0]).id);
    draw();
  }

  function ruleText(r) {
    return [r.id, r.title, r.source, ...r.covers, ...r.covers.map(c => { const e = CAT[c]; return e ? `${e.change} ${e.detect} ${e.fix || ""}` : ""; }),
      ...r.examples.map(x => x.before)].join(" ").toLowerCase();
  }

  function draw() {
    if (!RULES) return;
    const q = $("#rq").value.toLowerCase().trim(), tier = $("#rtier").value, kind = $("#rkind").value;
    const list = RULES.filter(r => (!tier || r.tier === tier) && (!q || ruleText(r).includes(q)) &&
      (!kind || (kind === "fix") === r.examples.some(x => x.outcome === "fix")));
    const plat = !tier && !kind && (!q || "platform checklist".includes(q) || Object.keys(PLATFORM).some(k => k.toLowerCase().includes(q)));
    $("#ruleList").innerHTML = list.map(r => {
      const n = o => r.examples.filter(x => x.outcome === o).length;
      return `<button class="ritem ${r.id === ruleSel ? "sel" : ""}" data-rule="${esc(r.id)}" aria-pressed="${r.id === ruleSel}">
        <span class="row" style="justify-content:space-between"><span class="rid">${esc(r.id)}${r.optional ? " · optional" : ""}</span>${tierPill(r.tier)}</span>
        <span class="t">${esc(r.title)}</span><span class="m">#${r.position} · ${n("fix")} fix · ${n("review")} review · ${n("noop")} no change</span></button>`;
    }).join("") + (plat ? `<button class="ritem ${ruleSel === "__platform" ? "sel" : ""}" data-rule="__platform">
        <span class="row" style="justify-content:space-between"><span class="rid">PLATFORM</span>${tierPill("INFO")}</span>
        <span class="t">Platform checklist</span><span class="m">Catalogue entries decided outside the repository</span></button>` : "")
      || `<div class="empty">No rules match.</div>`;
    drawRule();
  }

  function catHtml(id) {
    const e = CAT[id]; if (!e) return `<div class="cat"><code>${esc(id)}</code></div>`;
    return `<div class="cat"><div class="h"><a href="/coverage?q=${encodeURIComponent(e.id)}" data-link><code>${esc(e.id)}</code></a>${tierPill(e.tier)}
      <span class="rule-chip act-${esc(e.action)}">${esc(e.action.replace("_", " "))}</span><span class="hint" style="margin:0">ansible ${esc(e.version)} · ${esc(e.scope)}</span></div>
      <p>${richText(e.change)}</p><p><b>Detect:</b> ${richText(e.detect)}</p>${e.fix ? `<p><b>Fix:</b> ${richText(e.fix)}</p>` : ""}
      <p class="hint" style="margin:2px 0 0">${esc(e.source)}</p></div>`;
  }

  function drawRule() {
    const box = $("#ruleDetail");
    if (ruleSel === "__platform") {
      const ids = Object.keys(PLATFORM).filter(k => !RULES.some(r => r.covers.includes(k))).sort();
      box.innerHTML = `<h2 class="big">Platform checklist</h2>
        <p class="hint">These catalogue entries cannot be decided from repository files (target hosts, the EE image, collection changelogs)
        or need no change. They are printed on every certificate for the platform team.</p>
        ${ids.map(id => `<div style="margin-top:10px"><div class="note warn" style="margin:0 0 -4px">${esc(PLATFORM[id])}</div>${catHtml(id)}</div>`).join("")}`;
      return;
    }
    const r = RULES.find(x => x.id === ruleSel); if (!r) { box.innerHTML = `<div class="empty">Select a rule.</div>`; return; }
    const ex = r.examples[exSel] || r.examples[0];
    let h = `<div class="row" style="justify-content:space-between;align-items:flex-start"><div><span class="rid" style="font-size:14px">${esc(r.id)}</span>
        <h2 class="big">${esc(r.title)}</h2></div>${tierPill(r.tier)}</div>
      <dl class="meta"><dt>Runs</dt><dd>#${r.position} of ${RULES.length}${r.optional ? " · optional, off by default (enable in Settings)" : ""}</dd>
        <dt>Applies to</dt><dd>${r.file_kinds.map(k => `<code>${esc(k)}</code>`).join(" ")}</dd><dt>Source</dt><dd>${esc(r.source)}</dd>
        <dt>Files</dt><dd><a href="/?rule=${encodeURIComponent(r.id)}" data-link>Files where ${esc(r.id)} fired →</a></dd></dl>`;
    h += `<h3>Catalogue entries implemented (${r.covers.length})</h3>${r.covers.map(catHtml).join("") || `<p class="hint">Internal rule (not in the catalogue).</p>`}`;
    h += `<h3>Playbook examples (${r.examples.length})</h3>`;
    if (r.examples.length) {
      h += `<div class="seg-tabs wrap">${r.examples.map((x, i) => `<button class="${x === ex ? "on" : ""}" aria-pressed="${x === ex}" data-ex="${i}">${OUT[x.outcome]}${x.name ? " · " + esc(x.name) : ""}</button>`).join("")}</div>`;
      h += exampleHtml(ex);
    } else h += `<p class="hint">No examples.</p>`;
    box.innerHTML = h;
  }

  function codeBox(cap, text) {
    let lines = text.split("\n");
    if (lines.length && lines[lines.length - 1] === "") lines = lines.slice(0, -1);
    return `<div class="code"><div class="cap">${esc(cap)}</div><pre>${lines.map(t => `<span class="ln">${esc(t)}</span>`).join("")}</pre></div>`;
  }
  function exampleHtml(x) {
    const kind = x.file_kind ? ` · file type <code>${esc(x.file_kind)}</code>` : "";
    if (x.outcome === "review") return `<div class="outcome note warn">The rule cannot change this with certainty: this code is <b>left unchanged</b> and the file is marked REVIEW with a finding${kind}.</div>${codeBox("Input · left unchanged", x.before)}`;
    if (x.outcome === "noop") return `<div class="outcome note ok">Already correct, or out of the rule's scope: <b>no change and no finding</b>${kind}.</div>${codeBox("Input · no change", x.before)}`;
    return `<div class="outcome note ok">Converted automatically and proven equivalent; changed lines are highlighted${kind}.</div>
      ${sbsHtml(lineOps(x.before.split("\n"), x.after.split("\n")), "Before · Ansible 2.9", "After · ansible-core 2.16")}`;
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("#rq").oninput = draw; $("#rtier").onchange = draw; $("#rkind").onchange = draw;
    $("#ruleList").addEventListener("click", e => {
      const b = e.target.closest("[data-rule]"); if (!b) return;
      ruleSel = b.dataset.rule; exSel = 0; setQuery({id: ruleSel}); draw();
      if (innerWidth < 1100) $("#ruleDetail").scrollIntoView({behavior: "smooth"});
    });
    $("#ruleDetail").addEventListener("click", e => { const b = e.target.closest("[data-ex]"); if (b) { exSel = +b.dataset.ex; drawRule(); } });
  });

  Pages.rules = {enter};
})();
