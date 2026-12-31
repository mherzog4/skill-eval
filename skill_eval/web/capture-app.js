"use strict";

const $ = (id) => document.getElementById(id);
let token;
let digest;
let busy = false;

function dirty() { $("save").disabled = true; }

function render(data) {
  $("warning").textContent = data.warning;
  const saved = data.draft;
  const value = saved || data.preview;
  digest = data.preview?.preview_sha256;
  $("heading").textContent = saved ? `Saved draft: ${saved.draft_id}` : "Failure preview · not saved";
  $("editor").hidden = Boolean(saved);
  $("saved").hidden = !saved;
  $("items").replaceChildren();
  const order = ["assistant", "tool_result", "task", "tool_call", "artifact", "version"];
  for (const item of [...value.items].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind))) {
    const section = document.createElement("section");
    const heading = document.createElement("h3");
    heading.textContent = `${item.kind} · ${item.id}`;
    const content = document.createElement("pre");
    content.textContent = item.text;
    section.append(heading, content);
    if (!saved) {
      const label = document.createElement("label");
      const remove = document.createElement("input");
      remove.type = "checkbox";
      remove.value = item.id;
      remove.name = "remove";
      remove.addEventListener("change", dirty);
      label.append(remove, document.createTextNode(` Remove ${item.id}`));
      section.append(label);
    }
    $("items").append(section);
  }
  if (saved) {
    $("saved-failure").textContent = saved.failure;
    $("source").textContent = JSON.stringify(saved.source, null, 2);
    $("notice").textContent = "Draft saved. Use draft show or draft review with this ID after restart. This is not a passing result.";
  } else {
    $("failure").value = value.failure;
    $("find").value = "";
    $("save").disabled = !value.failure.trim();
    $("notice").textContent = "Inspect the preview. Nothing is saved until you approve.";
  }
}

async function mutate(route, body) {
  if (busy) return;
  busy = true;
  $("preview").disabled = true;
  $("save").disabled = true;
  try {
    const response = await fetch(route, {method: "POST", headers: {"Content-Type": "application/json", "X-Review-Token": token}, body: JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Cannot save local data.");
    render(data);
  } catch (error) {
    $("notice").textContent = error.message;
  } finally {
    busy = false;
    $("preview").disabled = false;
  }
}

$("preview").addEventListener("click", () => mutate("/api/capture/preview", {
  remove: [...document.querySelectorAll('input[name="remove"]:checked')].map((input) => input.value),
  redact: $("find").value ? [{find: $("find").value, replace: $("replacement").value}] : [],
  failure: $("failure").value,
}));
$("save").addEventListener("click", () => mutate("/api/capture/save", {approve: true, preview_sha256: digest}));
for (const id of ["find", "replacement", "failure"]) $(id).addEventListener("input", dirty);
fetch("/api/capture").then(async (response) => {
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Cannot load local data.");
  token = data.token;
  render(data);
}).catch((error) => { $("notice").textContent = error.message; });
