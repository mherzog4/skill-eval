"use strict";

const byId = (id) => document.getElementById(id);
const pretty = (value) => typeof value === "string" ? value : JSON.stringify(value, null, 2);
const emptyLabel = () => ({ verdict: null, note: "", categories: [], revision: 0 });
let run, labels, token, display, saveTimer, index = 0, choice = null, dirty = false, pending = null;
const history = [];
const notice = (message) => { byId("notice").textContent = message; };

function render() {
  const item = run.records[index];
  const test = run.dataset.cases[index];
  const label = labels[test.id] || emptyLabel();
  choice = label.verdict;
  dirty = false;
  byId("heading").textContent = test.id;
  byId("case-status").textContent = `${index + 1} / ${run.records.length} · Source: ${test.source} · Sampling: ${run.dataset.sampling}`;
  byId("progress").textContent = `${Object.values(labels).filter((l) => l.verdict !== null).length} / ${run.records.length} reviewed`;
  byId("input").textContent = display[index].input;
  byId("output").textContent = pretty(item.result.output);
  byId("runner-error").textContent = item.result.error || "";
  const diagnostic = display[index].diagnostic;
  byId("diagnostic").textContent = `${diagnostic.phase} / ${diagnostic.category}\n${diagnostic.detail}\nNext step: ${diagnostic.next_step}`;
  byId("case-meta").textContent = display[index].metadata;
  byId("criteria").textContent = display[index].criteria;
  byId("checks").textContent = pretty(item.evaluation);
  byId("provenance").textContent = display[index].provenance;
  byId("human-status").textContent = label.verdict ? `Reviewed: ${label.verdict} · Revision ${label.revision}` : "Unreviewed / deferred";
  byId("note").value = label.note;
  byId("categories").value = label.categories.join("\n");
  byId("pass").setAttribute("aria-pressed", String(choice === "pass"));
  byId("fail").setAttribute("aria-pressed", String(choice === "fail"));
  byId("jump").value = String(index);
  byId("prev").disabled = index === 0;
  byId("next").disabled = index === run.records.length - 1;
  byId("undo").disabled = history.length === 0;
  const steps = byId("steps");
  steps.replaceChildren();
  if (!item.result.steps.length) steps.textContent = "No visible steps were supplied.";
  item.result.steps.forEach((step, n) => {
    const detail = document.createElement("details");
    detail.className = step.kind;
    const summary = document.createElement("summary");
    summary.textContent = `${n + 1}. ${step.kind === "tool" ? `Tool: ${step.tool}` : "Assistant"}`;
    const content = document.createElement("pre");
    content.textContent = display[index].steps[n];
    detail.append(summary, content);
    steps.append(detail);
  });
}

async function postLabel(caseId, payload) {
  const response = await fetch("/api/label", {
    method: "POST", headers: { "Content-Type": "application/json", "X-Review-Token": token },
    body: JSON.stringify({ case_id: caseId, label: payload })
  });
  const body = await response.json();
  if (!response.ok) throw new Error(`${body.error} Your fields are still here. Copy notes before a reload.`);
  return body;
}

function lock(locked) {
  document.querySelectorAll("button, textarea, select").forEach((element) => { element.disabled = locked; });
  if (!locked) {
    byId("prev").disabled = index === 0;
    byId("next").disabled = index === run.records.length - 1;
    byId("undo").disabled = !history.length;
  }
}

async function save() {
  clearTimeout(saveTimer);
  if (pending) return pending;
  if (!dirty) return true;
  const caseId = run.records[index].case_id;
  const previous = labels[caseId] || emptyLabel();
  const payload = { verdict: choice, note: byId("note").value,
    categories: byId("categories").value.split("\n").map((s) => s.trim()).filter(Boolean), revision: previous.revision };
  lock(true);
  notice("Save in progress…");
  pending = (async () => {
    try {
      labels[caseId] = await postLabel(caseId, payload);
      history.push({ caseId, previous });
      render();
      notice("Saved locally.");
      return true;
    } catch (error) {
      notice(`Save failed: ${error.message}`);
      return false;
    } finally { lock(false); pending = null; }
  })();
  return pending;
}

async function navigate(next) {
  if (pending) return;
  if (await save()) {
    index = Math.max(0, Math.min(run.records.length - 1, next));
    render();
    notice("All displayed labels are saved.");
  } else { byId("jump").value = String(index); }
}

async function judge(verdict) {
  if (pending) return;
  choice = verdict;
  if (verdict !== "fail") byId("categories").value = "";
  dirty = true;
  await save();
}

async function undo() {
  if (pending || !history.length) return;
  if (dirty && !(await save())) return;
  const entry = history[history.length - 1];
  lock(true);
  try {
    const old = entry.previous;
    pending = postLabel(entry.caseId, { verdict: old.verdict, note: old.note,
      categories: old.categories, revision: labels[entry.caseId].revision });
    labels[entry.caseId] = await pending;
    history.pop();
    index = run.records.findIndex((r) => r.case_id === entry.caseId);
    render();
    notice("Last save undone. The prior label is saved locally.");
  } catch (error) { notice(`Undo failed: ${error.message}`); }
  finally { pending = null; lock(false); }
}

async function start() {
  lock(true);
  try {
    const response = await fetch("/api/run");
    if (!response.ok) throw new Error("Cannot load review data.");
    ({ run, labels, token, display } = await response.json());
    Object.setPrototypeOf(labels, null);
    run.records.forEach((item, n) => {
      const option = document.createElement("option");
      option.value = String(n);
      option.textContent = item.case_id;
      byId("jump").append(option);
    });
    render();
    lock(false);
    notice("Ready. Inspect the trace before you select a judgment.");
  } catch (error) { notice(error.message); return; }
  byId("prev").onclick = () => navigate(index - 1);
  byId("next").onclick = () => navigate(index + 1);
  byId("jump").onchange = () => navigate(Number(byId("jump").value));
  byId("pass").onclick = () => judge("pass");
  byId("fail").onclick = () => judge("fail");
  byId("defer").onclick = () => judge(null);
  byId("save").onclick = save;
  byId("undo").onclick = undo;
  ["note", "categories"].forEach((id) => {
    byId(id).oninput = () => { dirty = true; notice("Unsaved changes. Leave the field or select Save notes."); };
    byId(id).onchange = () => { clearTimeout(saveTimer); saveTimer = setTimeout(save, 300); };
  });
  document.addEventListener("keydown", (event) => {
    if (pending) return;
    if ((event.ctrlKey || event.metaKey) && ["s", "Enter"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "Enter") navigate(index + 1); else save();
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) return;
    const actions = { "1": () => judge("pass"), "2": () => judge("fail"), d: () => judge(null),
      u: undo, ArrowLeft: () => navigate(index - 1), ArrowRight: () => navigate(index + 1) };
    if (actions[event.key]) { event.preventDefault(); actions[event.key](); }
  });
  window.addEventListener("beforeunload", (event) => { if (dirty || pending) { event.preventDefault(); event.returnValue = ""; } });
}
start();
