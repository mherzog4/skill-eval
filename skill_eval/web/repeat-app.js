"use strict";
const byId = (id) => document.getElementById(id);
const json = (value) => JSON.stringify(value, null, 2);
async function reload() {
  byId("status").textContent = "Loading evidence…";
  try {
    const response = await fetch("/api/repeat", {cache: "no-store"});
    if (!response.ok) throw new Error("Cannot load local evidence.");
    const value = await response.json();
    byId("warning").textContent = value.warning;
    byId("schedule").textContent = json({schedule_sha256: value.schedule_sha256, state: value.state,
      max_concurrency: value.max_concurrency, trials: value.trials, order: value.order,
      discovery: value.discovery, budget: value.budget, schedule: value.schedule, execution_approval: value.execution_approval});
    byId("budget").textContent = json({budget_consumption: value.budget_consumption, usage: value.usage,
      execution: value.execution, counts: value.counts});
    byId("variation").textContent = json({cases: value.cases, matched_attempts: value.matched_attempts,
      unmatched_attempts: value.unmatched_attempts, comparisons: value.comparisons});
    byId("attempts").replaceChildren();
    for (const row of value.results) {
      const article = document.createElement("article");
      const title = document.createElement("h3");
      title.textContent = `${row.ordinal}. ${row.case_id} / ${row.attempt_id} / ${row.condition}: ${row.status}`;
      const output = document.createElement("pre");
      output.className = "attempt-output";
      output.textContent = row.artifact.output ?? "No completed output. Unfinished work; no implicit resume.";
      const evidence = document.createElement("pre");
      evidence.className = "attempt-evidence";
      evidence.textContent = json(row);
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
