/* Settings (/settings): SCM connectors and conversion settings. */
"use strict";

const HOSTING = {bitbucket: {bitbucket_server: "Data Center / Server (self-hosted)", bitbucket_cloud: "Cloud (bitbucket.org)"},
                 github: {github: "Cloud (github.com)", github_enterprise: "Enterprise Server (self-hosted)"}};
const HELP = {
  github: "Use a fine-grained personal access token with read access to repository contents. Username can stay empty.",
  github_enterprise: "Server URL is your GitHub Enterprise address. Use a personal access token with repo read scope.",
  bitbucket_cloud: "Enter your Bitbucket username with an app password / API token (Repositories: Read), or leave username empty to use a repository or workspace access token.",
  bitbucket_server: "Server URL is the Bitbucket base address. Enter your username and an HTTP access token with Repository read permission."};

function renderConnList() {
  const el = $("#connList"); if (!el) return;
  el.innerHTML = connectors.length ? connectors.map(c => `<div class="conn"><div><div class="n">${esc(c.name)}</div>
    <div class="m">${esc(c.base_url)}${c.username ? ` · ${esc(c.username)}` : ""} · token ${c.has_token ? "saved" : "missing"}</div><div id="t_${esc(c.id)}"></div></div>
    <div class="row nowrap"><button class="btn ghost" onclick="testConn('${esc(c.id)}')">Test</button><button class="btn ghost" onclick="editConn('${esc(c.id)}')">Edit</button>
    <button class="btn danger" onclick="delConn('${esc(c.id)}')">Delete</button></div></div>`).join("")
    : `<div class="empty">No connectors yet. Add a Bitbucket or GitHub connector to pull repositories by URL.</div>`;
}
async function loadSettings() {
  settings = await api("/api/settings");
  $("#target").value = settings.target; $("#level").value = settings.validation_level;
  $("#autoRem").checked = settings.auto_remediation; $("#synVal").checked = settings.syntax_validation; $("#instColl").checked = settings.install_collections !== false;
  $("#engine").className = "pill " + (settings.engine_ready ? "s-ok" : "s-warn");
  $("#engine").textContent = settings.engine_ready ? "Ready" : "Not configured";
  $("#ver").textContent = `v${settings.version}`;
  await loadConnectors();
}
async function saveSettings() {
  try {
    await api("/api/settings", {method: "PUT", json: {validation_level: $("#level").value, auto_remediation: $("#autoRem").checked, syntax_validation: $("#synVal").checked, install_collections: $("#instColl").checked}});
    note("#setMsg", "ok", "Settings saved. They apply to new runs.");
  } catch (e) { note("#setMsg", "err", e.message); }
}
function fillHosting(scm, type) {
  $("#cfType").innerHTML = Object.entries(HOSTING[scm]).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
  if (type) $("#cfType").value = type;
  onHosting();
}
function onHosting() {
  const t = $("#cfType").value, d = settings.scm_types[t];
  $("#cfBase").disabled = !!d.base;
  if (d.base) $("#cfBase").value = d.base;
  else if (Object.values(settings.scm_types).some(x => x.base && x.base === $("#cfBase").value)) $("#cfBase").value = "";
  $("#cfBase").placeholder = t === "github_enterprise" ? "https://github.company.com" : "https://bitbucket.company.com";
  $("#cfUser").placeholder = d.default_user ? "optional" : "required";
  $("#cfHelp").textContent = HELP[t];
}
async function editConn(id, scmPref) {
  if (!settings) settings = await api("/api/settings");
  const c = connectors.find(x => x.id === id);
  $("#connForm").classList.remove("hidden"); note("#cfMsg");
  $("#cfTitle").textContent = c ? "Edit connector" : "Add connector";
  $("#cfId").value = c?.id || "";
  $("#cfScm").value = c?.scm || scmPref || "bitbucket";
  $("#cfBase").value = c?.base_url || "";
  fillHosting($("#cfScm").value, c?.type);
  if (c && !settings.scm_types[c.type].base) $("#cfBase").value = c.base_url;
  $("#cfUser").value = c?.username || ""; $("#cfToken").value = ""; $("#cfToken").placeholder = c?.has_token ? "•••••••• (unchanged)" : "";
  $("#cfCa").value = c?.ca_bundle || ""; $("#cfTls").checked = c ? c.verify_tls : true;
  $("#cfScm").focus();
}
async function saveConn() {
  const SCMN = {github: "GitHub", bitbucket: "Bitbucket"};
  const id = $("#cfId").value, body = {name: SCMN[$("#cfScm").value], type: $("#cfType").value, base_url: $("#cfBase").value, username: $("#cfUser").value,
    token: $("#cfToken").value, verify_tls: $("#cfTls").checked, ca_bundle: $("#cfCa").value};
  try {
    await api(id ? `/api/connectors/${id}` : "/api/connectors", {method: id ? "PUT" : "POST", json: body});
    $("#connForm").classList.add("hidden"); await loadConnectors();
  } catch (e) { note("#cfMsg", "err", e.message); }
}
async function testConn(id) {
  $("#t_" + id).innerHTML = `<div class="hint">Testing…</div>`;
  try { const r = await api(`/api/connectors/${id}/test`, {method: "POST"}); $("#t_" + id).innerHTML = `<div class="note ok">${esc(r.message)}</div>`; }
  catch (e) { $("#t_" + id).innerHTML = `<div class="note err">${esc(e.message)}</div>`; }
}
async function delConn(id) {
  if (!confirm("Delete this connector? Its saved token will be removed.")) return;
  await api(`/api/connectors/${id}`, {method: "DELETE"}); loadConnectors();
}

document.addEventListener("DOMContentLoaded", () => {
  $("#cfScm").onchange = () => fillHosting($("#cfScm").value);
  $("#cfType").onchange = onHosting;
});
Pages.settings = {enter: () => loadSettings().catch(e => note("#setMsg", "err", e.message))};
Pages.architecture = {};
