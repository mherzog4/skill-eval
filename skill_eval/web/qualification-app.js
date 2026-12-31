"use strict";

const $ = (id) => document.getElementById(id);
let token;
let state;
let busy = false;
let dirty = false;

function approvalReady() {
  $("approve").disabled = busy || dirty || state?.status !== "awaiting_approval" || !$("confirm").checked || !$("note").value.trim();
}

function render(data) {
  state = data.qualification;
  dirty = false;
  $("heading").textContent = `Qualify captured case: ${data.draft.draft_id}`;
  $("notice").textContent = `${state.status} · revision ${state.revision} · gate eligible: ${state.gate_eligible}`;
  $("evidence").textContent = JSON.stringify(state.evidence, null, 2);
  $("approval").textContent = JSON.stringify(state.approval, null, 2);
  $("items").replaceChildren();
  $("task").replaceChildren();
  $("broken").replaceChildren();
  for (const item of data.draft.items) {
    const section = document.createElement("section");
    const heading = document.createElement("h3");
    heading.textContent = `${item.kind} · ${item.id}`;
    const content = document.createElement("pre");
    content.textContent = item.text;
    section.append(heading, content);
    $("items").append(section);
    let target = null;
    if (item.kind === "task") target = "task";
    else if (["assistant", "artifact", "tool_result"].includes(item.kind)) target = "broken";
    if (target) {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = `${item.kind} · ${item.id}`;
      $(target).append(option);
    }
  }
  const spec = state.proposal?.spec;
  if (spec) {
    $("task").value = spec.task_id;
    $("broken").value = spec.broken_item_id;
  }
  $("outcome").value = spec?.outcome || "";
  $("check").value = JSON.stringify(spec?.check || {id: "outcome", kind: "contains", text: ""}, null, 2);
  $("correct").value = JSON.stringify(spec?.correct_result || {case_id: data.draft.draft_id, status: "ok", output: ""}, null, 2);
  $("confirm").checked = false;
  $("note").value = "";
  approvalReady();
}

async function load() {
  try {
    const response = await fetch("/api/qualification");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Cannot load local data.");
    token = data.token;
    render(data);
  } catch (error) {
    $("notice").textContent = error.message;
    dirty = true;
    approvalReady();
  }
}

async function mutate(route, extra) {
  if (busy) return;
  busy = true;
  $("propose").disabled = true;
  $("reload").disabled = true;
  approvalReady();
  try {
    const response = await fetch(route, {method: "POST", headers: {"Content-Type": "application/json", "X-Review-Token": token},
      body: JSON.stringify({revision: state.revision, state_sha256: state.state_sha256, ...extra})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Cannot save local data.");
    render(data);
  } catch (error) {
    $("notice").textContent = `${error.message} Reload saved state before approval.`;
    dirty = true;
  } finally {
    busy = false;
    $("propose").disabled = false;
    $("reload").disabled = false;
    approvalReady();
  }
}

$("propose").addEventListener("click", () => {
  try {
    mutate("/api/qualification/propose", {proposal: {task_id: $("task").value, broken_item_id: $("broken").value,
      outcome: $("outcome").value, check: JSON.parse($("check").value), correct_result: JSON.parse($("correct").value)}});
  } catch (error) {
    $("notice").textContent = `Invalid proposal JSON: ${error.message}`;
  }
});
$("approve").addEventListener("click", () => mutate("/api/qualification/approve", {approve: $("confirm").checked, note: $("note").value}));
for (const id of ["task", "broken", "outcome", "check", "correct"]) $(id).addEventListener("input", () => { dirty = true; approvalReady(); });
$("confirm").addEventListener("change", approvalReady);
$("note").addEventListener("input", approvalReady);
$("reload").addEventListener("click", load);
load();
