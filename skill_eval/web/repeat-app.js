"use strict";
const byId = (id) => document.getElementById(id);
async function reload() {
  byId("status").textContent = "Loading evidence…";
  try {
    const response = await fetch("/api/repeat", {cache: "no-store", headers: {"X-Review-Display": "exact"}});
    if (!response.ok) throw new Error("Cannot load local evidence.");
    const value = await response.json();
    byId("warning").textContent = value.warning;
    for (const id of ["schedule", "budget", "variation"]) {
      byId(id).textContent = value.display[id];
    }
    byId("attempts").replaceChildren();
    for (const [index, row] of value.results.entries()) {
      const article = document.createElement("article");
      const title = document.createElement("h3");
      title.textContent = `${row.ordinal}. ${row.case_id} / ${row.attempt_id} / ${row.condition}: ${row.status}`;
      const output = document.createElement("pre");
      output.className = "attempt-output";
      output.textContent = value.display.outputs[index];
      const evidence = document.createElement("pre");
      evidence.className = "attempt-evidence";
      evidence.textContent = value.display.results[index];
      article.append(title, output, evidence);
      byId("attempts").append(article);
    }
    byId("status").textContent = "Evidence loaded. Read-only; no execution routes.";
  } catch (error) {
    byId("status").textContent = error.message;
  }
}
byId("reload").addEventListener("click", reload);
reload();
