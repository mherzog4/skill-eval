# skill-eval

Compare agent task outcomes with and without an injected or explicitly installed skill. Use
[Harbor](https://www.harborframework.com/) for agents and Docker sandboxes.
Use `skill-eval` for skill variants, matched comparisons, and human review.
You can also import visible results from any agent.

The core application uses Python and its standard library. It has no accounts,
telemetry, or runtime dependencies. Harbor runs in a separate, optional uv tool
environment. The bundled demos need no API key. A successful check covers one
criterion. It does not certify a skill.

## Start and Docker-free demo

<!-- Runtime requirement and entry points from pyproject.toml and skill_eval/cli.py -->
Requires Python 3.11 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/).
The command adapter supports macOS and Linux. Import, reports, and review do not
require the command adapter.

```sh
git clone https://github.com/mherzog4/skill-eval.git
cd skill-eval
uv sync --locked
uv run --locked skill-eval --help
uv run --locked skill-eval demo --prefix demo
uv run --locked skill-eval review demo-before
```

Open the printed `http://127.0.0.1:8765` address. Use the exact address, not
`localhost`. To stop the server, press Ctrl+C.

The demo runs bundled synthetic adapter code. It does not call a model or
interpret skill instructions. The first run has two failures across three cases.
The second run passes all three cases. All cases start unreviewed.

```sh
uv run --locked skill-eval report demo-before
uv run --locked skill-eval check demo-after
uv run --locked skill-eval compare demo-before demo-after --ci
```

The tool never replaces an existing run. For another demo, use a new prefix or
omit `--prefix` for a generated value. The demo command returns zero after it
creates both runs, including the intentionally failed first run.

`uv sync --locked` installs the project into `.venv`. No manual activation is
necessary. `uv run --locked` uses that environment and rejects an outdated lockfile.
Commit `uv.lock` with dependency changes. The build uses setuptools. The application
still has no runtime dependencies or model SDK. Licensing is pending. No public
license is selected.

## Capture a failed Pi task as a private draft

Capture accepts an **explicitly supplied Pi 1.7.0 JSON event export**, not a Pi
session history file. Supply a JSONL stream or a JSON array of events. Capture
needs macOS or Linux. It does not start Pi, Harbor, Docker, commands, or models.
It does not read Pi history, settings, authentication, or private skills. It does
not upload data. No evaluation project or skill folder is required.

For a local browser preview:

```sh
uv run --locked skill-eval capture ./selected-events.jsonl \
  --artifact ./selected-answer.txt --draft-id observed-failure --port 8765
```

Open the printed loopback address. Outputs appear before task and tool-call
context. Select evidence to remove, enter literal redactions, and describe the
failure. Select **Apply changes and preview**. Inspect the sanitized text, then
select **Approve and save draft**. Nothing is written before approval. Stop with
Ctrl+C. Reload the same draft after restart:

```sh
uv run --locked skill-eval draft show observed-failure
uv run --locked skill-eval draft review observed-failure --port 8765
```

For CLI-only review, put secret matches and failure text in an edits file, not
in command arguments. Example `edits.json` (synthetic data only):

```json
{
  "remove": ["item-2"],
  "redact": [{"find": "SYNTHETIC_SECRET", "replace": "[REDACTED]"}],
  "failure": "The output has the wrong item count."
}
```

First inspect `capture ./selected-events.jsonl` to find evidence IDs. Then:

```sh
uv run --locked skill-eval capture ./selected-events.jsonl --edits ./edits.json
# Inspect every retained item. Copy preview_sha256 from this sanitized preview.
uv run --locked skill-eval capture ./selected-events.jsonl --edits ./edits.json \
  --approve --expect-preview PREVIEW_SHA256 --draft-id observed-failure
```

Repeat the same `--artifact` selections in both CLI commands, if used. The hash
binds approval to the exact sanitized preview, including the failure text.
Changing retained content or edits changes the hash. Do not redirect an
unsanitized preview into shared logs. Protect the edits file too. Browser edits
remain in memory until approval; a stopped unsaved preview cannot be recovered.

Only completed user/assistant text, assistant error text, model/provider/API
identifiers, tool execution names/IDs/arguments, and final tool-result text and
error flags are imported. Streaming updates, thinking blocks, signatures, images,
usage, system/custom messages, session paths, tool details, and unrelated fields
are not retained. Known sensitive argument keys are removed recursively.
**Text secrets are not detected automatically. Automated secret detection is not
a complete guarantee.** Inspect and remove or redact sensitive text yourself.
<!-- Redaction behavior and bounds from edit_preview in skill_eval/capture.py -->
JSON-shaped evidence is displayed as text. Redactions change decoded string
values, then encode the JSON again. Quotation marks, backslashes, and newlines
in replacements do not change its structure. Matches use the original string
values, not their displayed JSON escapes. Keys, numbers, and Boolean values stay
unchanged. Remove the item if a key or a non-string value contains private data.

Each `--artifact` selects one UTF-8 text file. Only its basename and selected text
are retained, after preview edits. No directory scan or export-supplied file
reference is followed. Inputs stay unchanged. Files are limited to 16 MiB for an
export, 128 KiB per artifact (at most 32), 256 KiB per evidence item, and 64 KiB for
edits or HTTP requests. Exports permit at most 5,000 events. Unsupported events,
malformed data, duplicate keys, non-finite numbers, traversal, symlinks (including
parent symlinks), and non-UTF-8 or NUL-containing artifacts are rejected.
Supply real paths where a
system directory is a symlink. Pi session headers must use session format 3.
Lifecycle, queue, retry, and compaction events are ignored, not saved. This is a
selected visible-event import, not a replay or a complete session archive.

Drafts use `.skill-eval/drafts/ID/draft.json`. Directories must be owner-only
(mode 700); files use mode 600. Existing shared storage permissions are rejected,
not silently changed. Saved drafts are read-only and existing IDs are never
replaced. Drafts have no checks, human verdict, or approved-case state. They never
enter run summaries, `check`, comparisons, or approved regression suites. Existing
run/import/label formats are unchanged. Only one local user should use a review
server; loopback access is not protection from other processes with that user's
permissions.

### Capture interfaces for follow-up work

`skill_eval.capture.preview(export, artifacts=(), pi_version=None)` and
`edit_preview(preview, spec)` return in-memory evidence. `present(preview)` adds
`preview_sha256`. `Drafts(root).save(preview, draft_id, expected)` and
`load(draft_id)` handle private immutable storage. `Capture(root, export=...,
artifacts=..., pi_version=..., draft_id=...)` provides `view()` and `update(route,
body)` for the shared review server. Omit `export` to load a read-only draft.

HTTP uses `GET /api/capture`, `POST /api/capture/preview` (the edits object), and
`POST /api/capture/save` (`{"approve":true,"preview_sha256":"..."}`). Responses
contain `preview`, `draft`, and `warning`; GET also returns the mutation token.
POST requires the exact loopback Origin and `X-Review-Token`. The existing review
server supplies bounded bodies, fixed routes, Host checks, and security headers.

Draft schema 1 has `kind: "failure_draft"`, `status: "draft"`, `draft_id`,
`created_at`, `source`, `items`, and `failure`. `source` has `format:
"pi-json-events"` and `pi_version` (null unless explicitly supplied with
`--pi-version 1.7.0`; this is a user declaration, not runtime verification).
Each evidence item has `id`, `kind` (`task`, `assistant`, `version`, `tool_call`,
`tool_result`, or `artifact`), and sanitized `text`. Qualification is stored
separately; it does not change these drafts.

## Qualify a captured case

```sh
uv run --locked skill-eval qualify review observed-failure --port 8765
```

Select a captured **user task** and broken assistant, tool-result, or artifact
item. Describe the intended task outcome, choose an existing deterministic
outcome check, and supply a correct result. Select **Evaluate proposal** to see
both evaluations. Only broken **fail** plus correct **pass** can qualify.
Missing fixtures, invalid checks, unchecked results, and evaluator errors cannot
qualify. Skill claims and tool presence (including skill read/load) are not
outcome checks. No supplied code or LLM judge is run.

Inspect the task, correct fixture, and check. Select the human confirmation box,
write an approval note, then select **Approve qualified case**. Evaluation alone
never grants approval. Reload restores the saved evidence and approval. Every
new proposal clears approval; edits to either fixture, the outcome, selected
task, or check require evaluation and human approval again.

For CLI use, save a proposal JSON file (use IDs from `draft show`):

```json
{
  "task_id": "item-0",
  "broken_item_id": "item-1",
  "outcome": "Return the answer required by the selected user task.",
  "check": {"id": "answer", "kind": "contains", "text": "correct answer"},
  "correct_result": {"case_id": "observed-failure", "status": "ok", "output": "correct answer"}
}
```

```sh
uv run --locked skill-eval qualify show observed-failure
# Copy revision and state_sha256 from show. Inspect both evaluations after propose.
uv run --locked skill-eval qualify propose observed-failure ./proposal.json \
  --revision 0 --expect-state STATE_SHA256
# Copy the NEW revision and state_sha256 from propose.
uv run --locked skill-eval qualify approve observed-failure \
  --revision 1 --expect-state NEW_STATE_SHA256 --approve \
  --note 'I checked the task, intended outcome, correct result, and check.'
```

Checks use the existing `contains`, `not_contains`, `json_equals`, and
`harbor_reward` formats. Missing reward metadata produces an evaluator error,
not a rejected broken result. Correct results use the existing result schema.
Selected assistant text is output; artifacts use their content; tool results use
their visible output with a visible tool step. No command is executed.

`skill_eval.qualification.QualifiedCases(root).load(draft_id)` returns validated
state, revision, `state_sha256`, status, and `gate_eligible`.
`validate(saved_state, draft)` verifies fixture/check hashes and schema versions,
the evaluator version/source hash, recomputed evidence, and bound human approval.
Only qualified state is gate-eligible; this does not run a gate or retain a suite.
Replay and retained suites use this boundary below. Existing
run/check/label formats are unchanged. A core evaluator source change fails closed
on old state.

Private, immutable revisions use `.skill-eval/qualified-cases/ID/N.json`, outside
runs and labels, with the same path and permission protections as drafts. Each
case permits at most 1,000 revisions; files are bounded to 16 MiB. Proposals and
HTTP bodies are bounded to 64 KiB. Revision plus state hash prevents stale saves,
including saves from another process. An explicitly imported portable case keeps
its approved revision in `imported.json`; later revisions continue from it.
Missing earlier history is not created. Local file hashes are not signatures.

HTTP uses `GET /api/qualification` and `POST /api/qualification/propose` or
`/api/qualification/approve`. POST includes `revision`, `state_sha256`, plus
`proposal` or `approve: true` and `note`. The browser uses `propose-text` with
raw check/fixture JSON strings; Python parses them without browser number
rounding. Server-formatted display strings preserve exact numeric evidence.
GET returns the mutation token. The shared loopback, Origin, token, Host, and
plain-text rendering protections apply.

## Replay one qualified captured case

Replay supports one **reconstructed**, single-step Python/shell task. It is not
exact historical replay. Original environment, skill, and model versions remain
unavailable or unverified. There is no availability probe or 100x/human-pilot
validation. Review the input files yourself; capture cannot recover missing files.

Create `selection.json` with only explicitly selected local inputs:

```json
{
  "environment": "python-3.11-bookworm",
  "context": "reconstructed",
  "source": "synthetic",
  "requirements": [],
  "required_files": ["input.txt"],
  "files": [{"source": "./selected-input.txt", "target": "input.txt"}],
  "skill": "./selected-skill",
  "agent": "pi",
  "model": "openai-codex/YOUR_PINNED_MODEL",
  "pi_oauth": true,
  "job_timeout": 600
}
```

The skill must be a selected directory with `SKILL.md`. Files must exactly match
the required list (1–32 files, at most 2 MiB total). Relative targets go under
`/app`; output is `/app/answer.txt` (reserved, not an input). Symlinks, parent traversal, overlapping file
paths, extra environment requirements, original-context requests, and unapproved
qualifications block planning. No extra task setup command, database, service,
or multi-step environment is supported. Declare `source` as `real` or `synthetic`;
this is a user declaration, not independent proof of a real-world failure.
The image is `python:3.11.14-slim-bookworm`, with one CPU, 512 MiB memory, a
120-second build limit, a 90-second agent limit, and a 30-second verifier limit.
Job timeout must be more than zero and at most 3600 seconds. Harbor keeps its
bounded subprocess and scoped Pi handoff/owned cleanup paths.

The supported model-backed agent is Pi **inside the container**: select
`"pi_oauth": true`, `"agent": "pi"`, and an `openai-codex/...` model. Its model
client and task tools share public network access; this is not provider-only
egress. Build and agent installation can download dependencies. Review that
policy in readiness and approve the exact plan before execution. The verifier
has no network. Passive review does not resolve or refresh access. Other model
agents and oracle are unsupported in this path. `nop` is offline and available
for diagnostics and fake-backend tests only.

```sh
uv run --locked skill-eval replay readiness observed-failure ./selection.json
# Optional read-only browser: add --port 8765 to readiness or show.
# Inspect files, settings, limits, and readiness_sha256 before planning.
uv run --locked skill-eval replay plan observed-failure ./selection.json \
  --name replay-1 --expect-readiness READINESS_SHA256
uv run --locked skill-eval replay show replay-1 --port 8765
# Stop the browser server. Inspect plan_sha256 and the exact command first.
# Only the next command can execute Harbor/Docker or spend model costs:
uv run --locked skill-eval replay run replay-1 \
  --trust-plan PLAN_SHA256 --approve-cost PLAN_SHA256
uv run --locked skill-eval review replay-1-replay
```

Readiness and planning do not run auth, provider, setup, skill instructions,
containers, or models. HTTP is read-only (`GET /api/replay`) and has no execution
or plan-write route. Without the installed-discovery contract below, plans contain
exactly one case, one `replay` skill condition, and one attempt, with no baseline,
retries, or extra arms. Legacy Harbor
comparisons still require a baseline and variants. No hand-written eval project
is needed. The tool generates the Harbor task and verifier.

The verifier checks only artifact availability. **The original qualified
`contains`, `not_contains`, or `json_equals` criterion is evaluated on the collected
UTF-8 artifact by `core.evaluate`**, then displayed in the existing run browser.
Qualification fixtures and criterion remain outside the agent image. Harbor
exposes the generated verifier to the container only after agent completion. Runtime and missing-output
errors cannot count as passes or semantic failures. Run review supports the
existing human labels. One passing artifact is not a skill-quality claim.

`skill_eval.replay.load_plan(store, plan_id)` is the passive, versioned loader for
later comparison work. It returns the plan, fingerprint, exact argv, and trial
count. Owner-only plan storage is under `experiments/ID`; the original plan and
seal are read-only. Task/skill bytes, executable flags, checks, qualification,
agent/model, and settings are fingerprinted. Changed snapshots, settings, or
qualification refuse execution: review readiness and create a **new** plan ID.

<!-- Replay import validation and exit codes from import_experiment and dispatch in skill_eval/harbor.py -->
External Harbor replay imports require the same seal and current qualification
approval. A new proposal, a missing fixture, or changed evidence rejects import
before any run is saved. A valid single-case import returns its own check result:
zero for a pass, nonzero for a failure or error. Import does not execute code or
resolve credentials.

Source edits do not change copied snapshots. Local hashes are not signatures or
protection against malicious code with the same user's permissions. Execution
needs both trust and cost consent for the same immutable plan hash. Real Docker
and model execution remain separately opt-in and were not validated for replay.

## Compare selected old/new replay artifacts and retain a regression case

First capture and qualify one case as shown above. Prepare two replay plans with
**the same approved task, check, input files, source, environment, agent, model,
and timeout**. Select the old skill directory in one selection file and the new
skill directory in the other. The skills are copied, not edited. Use separate
readiness hashes and new plan IDs, for example `old-skill` and `new-skill`.
No evaluation project is needed. Planning and review do not execute commands.

```sh
uv run --locked skill-eval comparison plan old-skill new-skill --name change-1
uv run --locked skill-eval comparison show change-1 --port 8765
# Inspect the two skill snapshots, task/check, settings and pair_sha256.
# Stop the server. These two approvals bind to the exact pair, not source paths.
uv run --locked skill-eval comparison run change-1 \
  --trust-plan PAIR_SHA256 --approve-cost PAIR_SHA256
uv run --locked skill-eval comparison show change-1 --port 8765
```

The pair has exactly two trials: one per selected replay plan, no implicit
baseline or retry. Both plans must be unexecuted for `comparison run`. If the
selected replay plans already have results, `comparison show` compares those
artifacts without another trial. A partially executed pair cannot be restarted;
inspect its results before preparing fresh plans and approvals. A durable
single-use claim also prevents restarting a pair after an interrupted command.
A shared atomic claim protects each Harbor experiment before authentication or
process startup, across replay, pair, repeat and gate entry points. A conflicting
or interrupted claim cannot start another trial; prepare a fresh plan instead of
deleting the claim. Execution or evaluator errors stop later arms; ordinary
criterion failures remain comparison evidence.

CLI JSON and the browser show old/new artifacts first, automatic check
transitions, the first failed criterion or runtime phase, activation observations,
and provenance. Missing skill-read evidence is **unknown**, not proof of use or
non-use. Reads do not prove that a skill caused an outcome. Incompatible plans
are rejected with an explanation. The existing `compare BEFORE_RUN AFTER_RUN`
command excludes changed case fingerprints and lists missing cases. Comparisons
use `core.compare`, not a new evaluator. Single-trial evidence is limited, not a
statistical or causal guarantee, production estimate, or human pilot.

Record a separate change decision in the browser, or through the CLI:

```sh
uv run --locked skill-eval comparison show change-1
# Copy the current state_sha256; a changed human label also makes this stale.
uv run --locked skill-eval comparison decide change-1 \
  --expect-state STATE_SHA256 --choice reject --note 'Keep this failure for regression checks.'
# Inspect the NEW state_sha256 after the decision.
uv run --locked skill-eval comparison retain change-1 \
  --expect-state NEW_STATE_SHA256 --suite selected-regression
uv run --locked skill-eval suite show selected-regression
```

Choices are `adopt`, `reject`, or `defer`. Each pair permits one final recorded
decision, only after both results exist. Decision notes are required. Decisions,
human outcome labels, and automatic results remain separate. Adopting never
converts a failure or error to a pass. Browser reload restores the decision;
stale saves are rejected. HTTP permits only passive review and a decision save,
not execution, retention, or export.

<!-- Portable suite content and validation from retain and read_bundle in skill_eval/suite.py -->
A retained suite contains one approved case version. Its private local directory
is `suites/NAME/`: `suite.json`, `seal.json`, and `context/RELATIVE_FILES`. It
preserves the approved expectation, broken/correct fixtures, qualification and
approval evidence, sanitized capture, context hashes and executable bits, and
old/new plan/run/skill provenance. Context names are normalized relative paths;
exported context contains no host source paths. Selected visible text can still
contain sensitive data: inspect it before export. Directories/files are
owner-only. Context is limited to 32 files and 2 MiB; JSON to 16 MiB. No archive
format, upload, installed-skill scan, or automatic export is used.

Discovery comparisons also retain each arm's discovery contract and permitted
activation observations. This includes natural or forced mode, control type,
installation settings, versions, and observation limits. Export and import keep
these fields unchanged. Older suites without these fields have no retained
discovery evidence; do not infer it from hashes. These historical records do not
grant consent for a later gate or change its selected execution conditions.

```sh
# Copy suite_sha256 from suite show. Export only the selected suite.
uv run --locked skill-eval suite export selected-regression ./local-case \
  --expect-suite SUITE_SHA256
uv run --locked skill-eval --store ./another-private-store suite import ./local-case \
  --name imported-case --expect-suite SUITE_SHA256
uv run --locked skill-eval --store ./another-private-store suite rebind imported-case ./equal-context \
  --expect-suite SUITE_SHA256
```

Explicit import restores the identical approved draft and qualification snapshot
in the new private store. It preserves timestamps, hashes and approval; it does
not invent prior revisions, re-approve the check, or change human labels.
Existing draft, qualification or suite IDs are rejected, never replaced. A later
proposal clears approval normally. An interrupted import can leave partial local
records that need inspection and manual cleanup; retry does not overwrite them.

Rebind checks equal relative names, bytes, and executable flags and returns a
local file mapping. It does not execute, install another draft, or grant
execution consent. New replay planning and approvals are still required;
this is reconstructed context, not historical replay. Mutated files/checks,
qualification/evaluator drift, or changed seals fail closed. Changes need a new
case version and affected approvals. Hashes are not signatures against a malicious
local owner. Import preserves the case version and immutable provenance, not
historical access to a model or environment.

Follow-up interfaces: `comparison.prepare(store, old_id, new_id, name)`,
`load_pair(store, name)`, and `ComparisonReview.view()` expose the bounded pair
for repeated schedules. `suite.load(store, name)` and `read_bundle(directory)`
validate a retained case and its context for the selected-suite gate below;
`suite_sha256` and `case.version_sha256` identify the selection. Natural skill
discovery and its separate diagnostic mode are described below.

Synthetic technical checks only:
`uv run --locked python -m unittest tests.test_comparison.ComparisonTests` and
`uv run --locked --group browser python -m tests.browser_comparison` (local Chrome).
They use real bounded fake-Harbor subprocesses and loopback browser traffic,
not Docker, models, private histories, or authentication.

## Repeat an exact OLD/NEW schedule with a trial and time budget

Select compatible sealed comparison pairs as above. Pair source runs can already
exist: repeats copy the approved **task and skill snapshots**, not those runs or
the original host files. Each slot generates a new one-case replay run and uses
the existing evaluator and `core.compare`. No pair call is counted as one trial.

```sh
uv run --locked skill-eval repeat plan --pair change-1 --name study-1 \
  --attempts 2 --order old,new --max-trials 4 --total-seconds 600
uv run --locked skill-eval repeat show study-1 --port 8765
# Inspect every schedule row and schedule_sha256. Stop the server before run.
uv run --locked skill-eval repeat run study-1 \
  --trust-plan SCHEDULE_SHA256 --approve-cost SCHEDULE_SHA256
uv run --locked skill-eval repeat show study-1 --port 8765
```

- Repeat `--pair ID` to select multiple cases explicitly, in case order. Each case
  ID can occur once. Each OLD/NEW pair must retain identical approved case hashes,
  qualification, agent/model, environment, network policy, and process timeout.
  Incompatible cases are refused, not included in a denominator.
- `--attempts` is 2–50 **per condition per case**. Trial count is
  `2 × attempts × pairs`, at most `--max-trials` and at most 100. Excess count is
  refused before planning; there is no silent truncation or extra arm. An unused
  allowance cannot add trials. There are at most 25 explicitly selected pairs.
- `--order old,new` or `new,old` is required. Schedule order is case, attempt,
  then that condition order. It is fixed, not randomized or counterbalanced.
  `p1-a1`, `p1-a2`, etc. identify attempt pairs; each condition has a distinct
  plan/run ID and ordinal. These fields stay in schedule metadata, **not case
  fingerprints**. The plan hash binds every slot, snapshot, setting, and budget.
- Only `--max-concurrency 1` is supported. Each Harbor call has one case, one
  condition, `--n-attempts=1`, and `--max-retries=0`. Semantic failures remain
  evidence and do not stop the schedule. Any execution/evaluation error stops
  it before another condition or attempt can start.
- `--total-seconds` is finite, more than 0, and at most 86400. A monotonic deadline
  starts at the durable execution claim. Provider setup is bounded by remaining
  time (and its existing 45-second maximum); each Harbor process is bounded by
  the lesser of remaining time and the sealed job timeout. No task/provider work
  starts after exhaustion. Process groups are killed on timeout/cancellation.
  Existing owned-container and temporary-credential cleanup still runs and can
  take additional time; the budget does not disable cleanup.
- The durable single-use claim prevents concurrent or repeated starts, even after
  interruption. There is **no resume or retry**. Scheduled child plans cannot run
  or import separately. Ctrl+C/SIGTERM preserve completed runs and identify every
  unfinished slot. A hard kill can leave `started_or_interrupted` state and
  unconfirmed cleanup. Deleting a credential file does not revoke access.
- `--max-tokens`, `--max-input-tokens`, and `--max-output-tokens` are refused:
  this runner/provider path does not enforce provider token limits.
  `--max-cost-usd` is also refused. Cost and OAuth usage are estimates, **not bill
  caps or billing records**. Missing usage remains unknown, not measured zero.

CLI JSON and the read-only browser show every output/check/error, run provenance,
matched/unmatched attempt pairs, pass/fail/error/skipped counts, per-case counts
and distinct-output variation, reported token/cost estimates, claimed trial slots,
completed evidence, elapsed time, and stopping reason. Claimed slots include setup
or interrupted dispatches; they are a conservative budget count, not proof of a
model call. A `skipped` result has no completed run and identifies whether it was
never started or started without completed evidence. HTTP cannot execute or save
decisions. Independent generated attempts are not repeated ratings. Counts are
descriptive only: no confidence, causal, production, 100x, or human-pilot claim.

Passive interfaces: `repeat.load_plan(store, name)` and `RepeatReview.view()`.
`repeat.execute(..., clock=time.monotonic)` and `cli.main(..., clock=...)` provide
the minimal clock seam for synthetic acceptance. Scheduling accepts explicit
pairs only. Installed relevant/irrelevant controls use these same pairs and the
same executor, as described below. The separate suite gate is also described below.

Synthetic checks (no real auth, Pi SDK, Docker, model calls, or uploads):
`uv run --locked python -m unittest tests.test_repeat.RepeatTests` and
`uv run --locked --group browser python -m tests.browser_repeat` (local Chrome).

## Pi-first installed skill discovery

Use the existing qualified-case, replay, comparison, and repeat commands. Add an
explicit contract to each replay selection. For a relevant request:

```json
"discovery": {"mode": "natural", "control": "relevant", "name": "selected-skill"}
```

Keep `skill` as the explicitly selected local directory. Use the same selected
skill snapshot for a second, **separately qualified unrelated request**, with
`"control": "irrelevant"`. Controls and artifact outcomes are human-approved
inputs. They are not inferred from the skill description or judged from reads.
Each case keeps its original approved artifact check and fingerprint.

For each case, also prepare an OLD baseline selection with `"skill": null` and
`"mode": "baseline"`. Keep the same control, name, task, files, model, versions,
and timeout. Run passive `replay readiness`, inspect its hash, then `replay plan`
for each of these four selections. The baseline has no job-injected skill and
no inherited host skills or settings. Its sole condition/run suffix is `baseline`,
not `replay`. The installed treatment keeps the `replay` suffix.

```sh
uv run --locked skill-eval comparison plan relevant-baseline relevant-installed --name relevant
uv run --locked skill-eval comparison plan irrelevant-baseline irrelevant-installed --name irrelevant
uv run --locked skill-eval repeat plan --pair relevant --pair irrelevant --name discovery-1 \
  --attempts 2 --order old,new --max-trials 8 --total-seconds 600
uv run --locked skill-eval repeat show discovery-1 --port 8765
# Inspect the schedule, controls, snapshots, settings, limits and SHA. Stop the server.
uv run --locked skill-eval repeat run discovery-1 \
  --trust-plan SCHEDULE_SHA256 --approve-cost SCHEDULE_SHA256
uv run --locked skill-eval repeat show discovery-1 --port 8765
```

Natural schedules require both controls and one unchanged skill snapshot and
agent/model configuration. They use all existing repeat bounds, exact trial
counts, single-use approvals, deadline, no-retry rules, and read-only HTTP routes.
There is no second execution engine, provider matrix, or hidden extra trial.

Pi 1.7.0 uses `DefaultResourceLoader` with the generated `/app` workspace and a
fresh trial HOME **set before Node 24 starts**. The selected snapshot and references
are installed at `<isolated-agentDir>/skills/<name>/SKILL.md`. Harbor's `--skill`
is only transport to guest staging here; it is not passed as an SDK skill path.
The loader has skills enabled, no extra paths, overrides, factories or packages,
and extensions/prompts/themes/context files disabled. It reloads before readiness
checks and session creation. Settings and session storage are in memory;
`projectTrusted:false` excludes project and ancestor resources. A fresh HOME also
excludes `HOME/.agents/skills`, which an empty agentDir alone would not exclude.
The scoped one-provider access handoff, `modelsPath:null`, `allowModelNetwork:false`,
low thinking, four tools, sequential execution and 90-second limit remain.
Compaction, agent/provider retries and cache warming are disabled. Guest Pi's
model client **and task tools** have public network access; the verifier is offline.
Source remains user-declared `real` or `synthetic`, not verified historical replay.

Passive readiness accepts a conservative frontmatter subset: unquoted single-line
scalar fields, a declared matching lowercase name, and a plain description starting
with an ASCII letter. Quotation marks and YAML metacharacters are refused even
inside scalars. Nested/quoted/block YAML is refused, not silently rewritten.
Missing, invalid, or disabled selected skills block readiness. The guest SDK must
also discover exactly the expected name/path, with no diagnostics (including
warnings) and model invocation enabled, then list that path in the session prompt.
A failed check is an execution-readiness diagnostic, never an empty treatment.

<!-- Snapshot read observation from skill_eval/pi_runtime/session.mjs and validation from skill_eval/discovery.py -->
Only files present in the installed snapshot before the prompt count as skill-file
reads. A file generated later does not enter that observation list. Reading it
does not prevent artifact grading. Imported observations still must match the
sealed snapshot.

Reports keep SDK discovery, prompt listing, successful `read` access to `SKILL.md`
and references, and forced context separate from approved outcome checks. A read
can cover only part of a file. Bash, aliases and other access are not observed.
Empty or absent observations mean **UNKNOWN**, not unused or activated. Reads do
not establish use or causation. Unwanted reads do not fail an unrelated artifact
check; an unwanted task outcome must have its own approved criterion. Only bounded
allowlisted metadata survives: 64 paths, at most 1000 characters each, four tool
counts capped at 1000, normalized installed paths under `/skill-eval-installed/skills/`.
No tool arguments, bodies, transcripts, errors or reasoning enter this summary.

If explicitly requested, set `"mode": "forced"` on a **new treatment plan**. It
adds the selected full file body to the task prompt. Compare it with a matching
baseline in a **separate** repeat schedule and approve that schedule's exact SHA,
trial count and cost. The report labels it `DIAGNOSTIC forced full-body context`.
It is not natural discovery. A forced schedule can have one relevant pair (at
least four trials); it never adds an arm to a natural schedule. Legacy selections
without this contract still use explicit-path injection, not natural discovery
and not full-body forcing.

Public API research used the installed **1.7.0 package only**: `docs/skills.md`,
`docs/sdk.md`, settings/configuration docs, SDK skills/settings/full-control examples,
and `dist/core/{resource-loader,package-manager,skills,settings-manager,sdk}` source
and loader types. No private installed skills, host configuration, or history was read.
Synthetic tests use executable fake Harbor/SDK boundaries, not that real SDK:

```sh
uv run --locked python -m unittest tests.test_discovery.DiscoveryTests tests.test_discovery_sdk.DiscoverySdkTests
uv run --locked --group browser python -m tests.browser_discovery
```

The Chrome check covers plan → bounded fake execution → report reload, both controls,
separate natural/forced labels, unknown observations, outcome separation, read-only
HTTP and mobile layout. This is technical validation only. No real authentication,
Harbor/Docker/model trial, effectiveness, 100x, or human-pilot claim is established.

## Gate an explicitly selected approved regression suite

The gate is CLI-only. It uses retained suites and the existing replay, matching,
execution, and deterministic check contracts. It makes one **fresh control and
candidate pair** per case, not a candidate-only comparison or an implicit prior
baseline. Both skills and the exact gate plan need new execution approval.
The retained case must have the identical approved qualification in the private
store. Explicit portable suite import restores that original approved snapshot,
so a fresh store can plan a gate without re-approval. The gate itself never
creates or rewrites check approvals or human labels.

Synthetic selection example, `gate-selection.json`:

```json
{
  "suites": [{"name": "selected-regression", "suite_sha256": "SUITE_SHA256"}],
  "control": "./synthetic-control",
  "candidate": "./synthetic-candidate",
  "agent": "nop",
  "model": null,
  "job_timeout": 10
}
```

Both selected directories need `SKILL.md`. `nop` is an offline diagnostic agent,
not an answer generator. For real execution, the existing guest Pi setup requires
`agent: "pi"`, `pi_oauth: true`, and an explicit `openai-codex/MODEL` identifier.
Pi 1.7.0 runs inside Harbor 0.18.0, not on the host. Its model client **and task
tools have public network access**; the verifier has no network. The replay image
is pinned to `python:3.11.14-slim-bookworm`, not an image digest. Selected model
identifiers do not prove provider-side version immutability or availability.
Source (`real`/`synthetic`) is inherited from the retained case as a declaration,
not independent verification. Context is reconstructed, not historical replay.

```sh
uv run --locked skill-eval gate plan gate-selection.json --name release-1
uv run --locked skill-eval gate show release-1
# Inspect each entry: case version, criteria, skill hashes, agent/model,
# environment, network policy, trial deadline, and control/candidate plan IDs.
# Use replay show PLAN_ID to inspect full snapshots, task/check and commands.
uv run --locked skill-eval gate run release-1 \
  --trust-plan PLAN_SHA256 --approve-cost PLAN_SHA256
uv run --locked skill-eval gate report release-1
```

`plan` and `show` are passive and return JSON. The gate permits 1–8 distinct
approved case IDs and exactly two sequential trials per case. Each Harbor process
has a selected deadline greater than zero and at most 300 seconds. The plan lists
`trials` and `max_process_seconds` (the sum of process deadlines). Pi may also
need up to 10 seconds of shutdown grace per process. Setup, auth handoff, image
builds outside the process, and local file validation are not a total wall-clock
SLA. There is **no token or dollar cap**. Cost consent approves the selected
model execution, not a guaranteed price. No retries or additional trials occur.
An interrupted gate is single-use; inspect its report and prepare a new plan.
Shared experiment claims prevent duplicate replay work across entry points.
Execution or evaluator errors stop remaining arms and cases. Completed results
remain available; unstarted work is explicit and cannot pass the gate.

`run` and `report` emit concise JSON to stdout and a human summary to stderr.
Reports contain case/version, criterion transitions, and compatible pair/plan/run
hashes. They exclude raw task, skill, output, fixture, transcript, reasoning,
review-note, and runtime-log contents. Exit codes:

- `0`: every selected control and candidate criterion passed.
- `1`: regression (`control pass -> candidate fail`) or a runtime error. Separate
  case statuses and counts distinguish them; runtime errors are not regressions.
- `3`: insufficient coverage, including missing results, an unapproved gate,
  unchecked evidence, or a failed control. Candidate success alone cannot pass.
- `2`: invalid input, incompatible or tampered evidence, changed qualification,
  unsupported replay, or stale/missing consent. An error goes to stderr; no valid
  report is issued. `130` means interrupted execution.

<!-- Overall gate status precedence from report in skill_eval/gate.py -->
Runtime errors take priority over regressions. A confirmed regression takes
priority over insufficient coverage in another case. Per-case statuses and counts
retain both findings; incomplete coverage cannot hide a confirmed regression.

A changed input/check/version, missing control, or non-replayable case never
silently passes. Reports recompute check validity from saved runs. Gate planning
reads retained immutable context bytes, not historical absolute host paths.
Hashes detect drift; they are not signatures against a malicious local owner.
Human labels, check approvals, and separate adoption decisions are never changed.

### Synthetic gate CI example and publication policy

Run the bounded local demonstrations (pass, regression, runtime and coverage):

```sh
uv run --locked python -m unittest tests.test_gate.GateTests -v
```

These use only generated synthetic fixtures and a real bounded fake Harbor
subprocess. No Harbor installation, Docker, model, auth exporter, or benchmark
network access is used. The normal unit CI runs these tests. The optional
`.github/workflows/gate-example.yml` runs the same fixed synthetic tests with
**manual dispatch only**, a hosted runner, a five-minute job timeout,
`contents: read`, and checkout credentials disabled. It has no selectable refs,
commands or downloads, and no model credentials, OIDC, write permissions, or
uploads. The existing privileged Docker demo is restricted to canonical repository
**default-branch pushes**, not PRs, forks, or other branch pushes.

The example is data until an operator merges it into the default branch:
GitHub requires the workflow file on the default branch for
[workflow_dispatch](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch).
Actual manual dispatch, registration, and protected-runner validation remain
**pending operator merge/setup**. No repository settings or environments were
created or verified. Do not run credentialed or privileged benchmarks on
untrusted fork PRs. A future credentialed setup needs independently protected
[environments](https://docs.github.com/en/actions/deployment/targeting-different-environments/managing-environments-for-deployment)
and runner restrictions, not just editable workflow branch checks. Never permit
arbitrary checkout refs, commands, or downloads in such a credentialed job.

All runs and reports stay local by default. Neither workflow uploads artifacts.
Do not automatically publish fixtures, skills, captures, transcripts, reasoning,
or `.skill-eval` contents. Publication requires a separate explicit human privacy
review and selection; even a hash-only report can reveal case identifiers.
These are synthetic technical checks, not a human pilot or production claim.

## Skill benchmarks with Harbor

<!-- Harbor commands, version, and manifest from skill_eval/harbor.py and skill_eval/harbor_data/ -->
Harbor manages agent setup, skill injection, Docker execution, and task verification.
This bridge supports **Harbor 0.18.0**, local single-step tasks, one attempt per
task, and one selected binary verifier criterion per task. It does not replace
Harbor's task format, agent integrations, or sandbox engine.

### No-key Docker demo

Requires a running local Docker daemon. The tool invokes
`uv tool run --python 3.13 --from harbor==0.18.0 harbor` only after explicit approval.
The tool environment uses Python 3.13. The core still supports Python 3.11 or newer.
The first execution can download that interpreter, Harbor, its dependencies, and a base image.

CAUTION: Trust the complete task, skill, image, and verifier before execution.
Docker access and Harbor setup can execute host code. A container is not a
security guarantee for hostile benchmark code. Model-backed agents can spend money.

```sh
uv run --locked skill-eval harbor init ./benchmark
uv run --locked skill-eval harbor run ./benchmark --name first-study \
  --variant candidate=./benchmark/skills/demo-helper \
  --agent oracle --trust-harbor
uv run --locked skill-eval review first-study-candidate
uv run --locked skill-eval compare first-study-baseline first-study-candidate --ci
```

The oracle is a **scripted synthetic fixture**, not a model. It reads an injected
formatting instruction and writes an output file. The baseline produces an
incorrect format. The injected variant produces the required format. This tests
execution, injection, output collection, and comparison. It does not prove that
a model benefits from the skill.

The baseline has `skill: null`. Each variant records its own skill snapshot.
The generated run IDs are `EXPERIMENT-baseline` and `EXPERIMENT-VARIANT`.
A baseline criterion failure is expected in this demo. `harbor run` returns zero
when all variants pass and no condition has an execution or evaluator error.
It returns one for a failed variant or an error in any condition.

### Your skill and tasks

Replace the synthetic task with your own Harbor task directories. Declare them
in `benchmark.json`:

```json
{
  "schema_version": 1,
  "sampling": "synthetic",
  "tasks": [
    {
      "id": "format-item",
      "path": "tasks/format-item",
      "source": "synthetic",
      "metadata": {"task": "formatting", "difficulty": "basic"},
      "reward": "reward",
      "artifact": "answer.txt"
    }
  ]
}
```

`path` is relative to the benchmark directory. Each task needs Harbor's
`instruction.md`, `task.toml`, environment, and programmatic verifier. The task
must declare a UTF-8 text output under Harbor's artifacts. `artifact` names that
file relative to the trial's `artifacts/` directory. `reward` selects a binary
key from `verifier_result.rewards`. Metadata and source use the generic case rules.

The bridge copies task and skill files before execution. It preserves executable
flags and records executable file lists. Ownership, special permission bits, and
other filesystem metadata are not preserved. It fingerprints task files,
instructions, executable flags, output selection, checks, and metadata. Source
edits do not change an existing snapshot. Modified snapshots reject import. Each folder is
limited to 256 entries and 2 MiB. A benchmark permits 1–100 tasks and 1–8 variants.
Symlinks, parent paths, nested tasks, multi-step tasks, and declared bundled task
skills are not supported. Add relevant review context to task metadata.

To inspect the plan without execution:

```sh
uv run --locked skill-eval harbor plan ./benchmark --name planned-study \
  --variant candidate=path/to/skill --agent codex --model YOUR_PINNED_MODEL
```

The command prints explicit argv arrays for the baseline and variants. It creates
snapshots and reserves run IDs, but it does not start Harbor, Docker, or a model.
You can execute those arrays with trusted orchestration. Then import the native
results without execution:

```sh
uv run --locked skill-eval harbor import planned-study
```

To execute the comparison directly, use `harbor run` instead of `harbor plan`
and add `--trust-harbor`. Use `--variant old=PATH --variant new=PATH` to compare
skill versions against the same baseline. Compare `STUDY-old` and `STUDY-new`
with the existing `compare` command. Select a built-in Harbor agent with `--agent`.
Custom import paths and ACP agent identifiers are not supported in this bridge.
Model-backed agents also require `--model`. No credentials belong in these flags.
Harbor manages provider authentication. No provider calls occur during plan,
import, or review.

### Readiness and safe diagnostics

```sh
uv run --locked skill-eval harbor readiness planned-study
# Explicitly allow a Docker probe and, for Pi OAuth, access resolution/refresh:
uv run --locked skill-eval harbor readiness planned-study --approve-readiness
```

The first command only verifies local snapshots. It does not start Docker, resolve
credentials, run tasks, or call a model. Active checks require the second flag and
still run no tasks. Native Harbor provider access remains unknown.

CLI reports and browser review show safe error phases, categories, and next steps.
Setup, access expiry, agent timeout, missing output, and malformed rewards remain
errors, not skill failures or human labels. Unsupported or older evidence shows an
unknown phase. A retry needs a fresh approved attempt; access is not extended.
Raw command output and provider error text are not retained by the scoped bridge.
Readiness does not guarantee execution. Forced termination can prevent cleanup.

### Configured Pi OAuth (explicit opt-in)

For an existing OpenAI Codex login in **Pi 1.7.0** (`@earendil-works/pi-coding-agent`), use:

```sh
uv run --locked skill-eval harbor run ./benchmark --name pi-study \
  --variant candidate=path/to/skill --agent pi \
  --model openai-codex/YOUR_PINNED_MODEL --pi-oauth --trust-harbor
```

This mode uses Pi's authentication API for that provider only. It does not copy
the full credential store or send a refresh token to Docker. Pi can refresh the
local login through its normal API. A private temporary file carries the access
token to each trial. The SDK reads and deletes that file before it starts the
agent, then keeps access in memory. Host temporary files are removed after each
condition, including on failure.

<!-- Early container ownership and checked cleanup from ScopedDockerEnvironment.start in skill_eval/pi_runtime/adapter.py and Handoff.stop_containers in skill_eval/pi_oauth.py -->
Scoped Pi uses a fixed Docker adapter that records ownership before container
startup. A timeout during startup or agent installation therefore leaves an
ownership record for cleanup. Cancellation also stops recorded containers.
The journal stays private on the host. Cleanup checks both Docker project and
working-directory labels; it does not remove unrelated containers. A forced `SIGKILL` or
power loss can prevent cleanup. Inspect only that job's private files and containers.
Removing a file does not revoke a token: it keeps its normal account permissions
and provider expiry. Trust the task and image.
Model requests send task and skill content to the selected provider.

Each handoff lasts at most 15 minutes. A setup delay or sleep can expire it before
model work starts. On macOS, prefix the run command with `caffeinate -i` to prevent
idle sleep for that command. An expired handoff is an execution error, not a skill failure.

Trials use the pinned Pi SDK, low thinking, four built-in tools (read, bash, edit,
write), sequential execution, and an independent 90-second process limit. The
baseline loads no skills. Variants load only their injected skill snapshots.
Host settings, instructions, extensions, prompt templates, and MCP tools are not
inherited. This is an isolated Pi SDK configuration, not the host's full Pi session.

The runner records its SDK configuration, token counts, cost estimates, tool-call
counts, and successful uses of the read tool on injected skill files. These are
observations, not pass criteria. Cost estimates are not account billing records.
It does not retain message bodies or reasoning. This mode retains only bounded native result files,
verifier JSON, and artifacts. It drops raw agent/setup logs and command output.

<!-- Native publication filter from safe_native in skill_eval/diagnostics.py and Handoff.publish in skill_eval/pi_oauth.py -->
The filter checks the types of retained scalar fields and skill-path lists.
Invalid nested values become fixed failure markers, not saved objects or valid
success evidence. Valid strings can still contain sensitive data; inspect outputs
before sharing them. Detected credentials are removed from retained output and
stop later conditions.

Plan, import, and review do not access credentials. With `--pi-oauth`, printed
Harbor commands need the managed temporary context: execute them with
`skill-eval harbor run --pi-oauth`, not as standalone shell commands.

### Interpretation and limits

The baseline has **no job-injected skill**. Task images and native agent setups
can contain other instructions. Keep them clean for a useful comparison. The
bridge rejects an explicit `environment.skills_dir`, but cannot inspect arbitrary
image contents. One stochastic trial does not establish a causal skill benefit.
Use representative tasks and independent repeats before stronger conclusions.

Only the configured programmatic binary verifier is supported. A reward of 1
passes its criterion. A reward of 0 fails it. Missing, Boolean, nonbinary, or
invalid rewards are errors. Trial exceptions, nonzero agent exit files, mismatched
provenance, unfinished trials, and absent declared outputs cannot pass. The bridge
does not calibrate an external verifier or support model-based verifier judgments.

This bridge imports the declared output, verifier outcome, hashes, timing, and
available agent/model version metadata. It does **not** import agent transcripts,
reasoning fields, or arbitrary logs. The existing generic import still accepts
visible assistant and tool events. Full Harbor trajectory review is deferred.

Jobs use local Docker, no automatic upload, no retries, and concurrency 1 by
default. `--concurrency` accepts 1–8. `--job-timeout` defaults to 600 seconds per
condition and permits at most 3600 seconds. Combined command output is limited to
256 KiB. After an error, later conditions do not execute and receive error records.
Harbor normally deletes its trial containers. A forced process timeout can leave
containers behind. Inspect only the containers from your job before cleanup.

Snapshots, native jobs, and bounded command logs stay under
`.skill-eval/experiments/EXPERIMENT/`. Native files can contain private paths,
credentials, or other sensitive data. They are ignored by Git. Do not publish
them without inspection. The package version is pinned, but image tags, native
agent versions, model behavior, and Harbor tool dependencies can still change.
Pin those inputs in your benchmark environment where necessary.

## A useful workflow

1. Collect cases that cover the tasks and conditions you care about.
2. Import an agent run, or explicitly execute a trusted adapter.
3. Inspect inputs, visible assistant messages, tool calls, results, and outputs.
4. Mark each case Pass, Fail, or Defer. Describe the first observed failure.
5. Add your own categories after repeated failures become clear.
6. Correct the skill or agent. Add a deterministic check for objective criteria.
7. Create another run. Compare matched cases and review regressions.

Human labels never change automated results. Automated checks never create human
labels. Defer keeps a case unreviewed and preserves its note. It clears failure
categories. There is no quality score or universal failure catalog.

The screen shows one case at a time. It provides labeled form fields, visible
save status, case selection, progress, and keyboard navigation. Judgment buttons
save immediately. Notes save after field changes or before navigation. Failed
saves retain the fields. Stale edits cannot silently replace another review.
Undo restores the last saved label during the current page session.

| Shortcut | Action |
| --- | --- |
| `1`, `2`, `D` | Pass, Fail, Defer |
| `←`, `→` | Previous case, next case |
| `U` | Undo last save |
| `Ctrl/Cmd+S` | Save notes |
| `Ctrl/Cmd+Enter` | Save and next |

Letter and arrow shortcuts do not run inside text fields or case selection.
Text and JSON stay plain text. Output strings remain unchanged, including duplicate
JSON keys. The server formats structured evidence before the browser can round large
integers. The screen does not render HTML, Markdown links, remote images, or tool
output as executable content.

## Dataset schema

<!-- Dataset schema enforced by dataset and validate_check in skill_eval/core.py -->
Use a JSON object with `schema_version: 1`, `sampling`, and `cases`.
Unknown structural fields, duplicate keys, non-finite numbers, and invalid IDs
are errors. Arbitrary case and runner metadata belongs in `metadata` objects.

```json
{
  "schema_version": 1,
  "sampling": "synthetic",
  "cases": [
    {
      "id": "receipt",
      "input": {"task": "receipt", "item": "paper lantern"},
      "source": "synthetic",
      "metadata": {"locale": "en", "difficulty": "basic", "split": "dev"},
      "checks": [
        {"id": "receipt-status", "kind": "json_equals", "path": ["status"], "value": "ready"}
      ]
    }
  ]
}
```

- `sampling`: `synthetic`, `representative`, `failure_selected`, or `other`.
- `source`: `synthetic` or `real` for each case. A synthetic dataset permits only synthetic cases.
- `input`: any JSON value. An adapter decides how to use it.
- `metadata`: optional JSON object. Reports group cases by each top-level key and exact JSON value.
- `checks`: optional list. No checks means `unchecked`, not `pass`.
- IDs: 1–80 ASCII letters, digits, underscores, or hyphens. The first character must be a letter or digit.

Use any sample size that supports your task. Small samples expose less variation.
Synthetic cases and failure-selected cases do not estimate production success.
Even a representative sample needs a sound collection process and adequate coverage.
The tool does not verify those conditions.

### Checks

<!-- Check kinds and status rules from validate_check and evaluate in skill_eval/core.py -->
| Kind | Required configuration | Pass condition |
| --- | --- | --- |
| `contains` | `id`, `kind`, `text` | Output contains the exact, case-sensitive, nonempty text. |
| `not_contains` | `id`, `kind`, `text` | Output does not contain that text. |
| `json_equals` | `id`, `kind`, `path`, `value` | Output parses as JSON, and the value at the path equals the expected JSON value. |
| `tool_called` | `id`, `kind`, `tool` | A visible call names that tool and has no `error` field. |
| `harbor_reward` | `id`, `kind`, `reward` | The selected imported Harbor verifier reward is binary 1. |

A `json_equals` path uses string object keys and nonnegative array indices.
An empty path selects the entire output. JSON equality ignores object key order
but preserves types. Boolean `true` is not the number `1`.
Invalid output JSON or an absent path fails that criterion.

A `tool_called` check can include an `arguments` object. It requires exact JSON
equality of the whole argument object. This check does not prove that an external
action occurred or that the agent used the result correctly. Inspect visible
steps for selection, argument, execution, and interpretation failures.

Each check returns `pass`, `fail`, or `error`. Each case returns `error` if the
runner or evaluator fails. Otherwise, any failed check makes the case fail.
A case passes only with at least one check and no failed or errored checks.
The built-in text, JSON, and tool assertions do not need model-judge calibration.
Unit tests verify their behavior. The Harbor check interprets an external binary
verifier result. It does not validate the verifier itself.

## Import results from an agent

<!-- Import contract enforced by imported and result in skill_eval/core.py -->
Save a results JSON file:

```json
{
  "schema_version": 1,
  "metadata": {"model": "your-pinned-model-version", "runner": "your-adapter-v1"},
  "results": [
    {
      "case_id": "receipt",
      "status": "ok",
      "output": "{\"status\":\"ready\",\"item\":\"paper lantern\"}",
      "steps": [
        {"kind": "assistant", "content": "A visible assistant message."},
        {"kind": "tool", "tool": "inventory", "arguments": {"item": "paper lantern"}, "result": {"stock": 4}}
      ],
      "metadata": {"seed": 12}
    }
  ]
}
```

```sh
uv run --locked skill-eval import path/to/skill path/to/cases.json path/to/results.json \
  --run-id baseline --skill-version v1
uv run --locked skill-eval review baseline
```

`output` must be a string. `steps` and `metadata` are optional. A tool step can
include an `error` string. An assistant step has only `kind` and `content`.
Only supply visible messages and tool events. Do not supply hidden reasoning.
These events are not a full reasoning trace.

A failed result uses `status: "error"` and a nonempty `error` string.
It can include partial output and steps. Missing results become runner errors.
Duplicate or unknown case IDs reject the import. Import and review never execute
commands, skill instructions, tool events, or evaluator code.

The `--metadata` option accepts another JSON object for run metadata. Its keys
must not conflict with imported run metadata. Model details are supplied by the
user, not inferred by the tool.

## Trusted command adapter

<!-- Execution contract and limits from skill_eval/cli.py and skill_eval/runner.py -->
CAUTION: Run only trusted code. The adapter has your permissions and inherited
environment. It can access files, networks, paid services, and credentials.
This runner is not a sandbox. A timeout cannot undo an external action.
Never put credentials in command arguments or test data.

```sh
uv run --locked skill-eval run skill_eval/demo_data/SKILL.md skill_eval/demo_data/cases.json \
  --run-id adapter-demo --trust-command --timeout 5 \
  --command uv run --locked python -m skill_eval.demo_runner --mode after
```

Put `--command` last. Each following token is an argv element. The tool uses
`Popen` with `shell=False`. It does not interpolate case values into commands.
Explicitly choosing a shell executable is still trusted code execution.

The tool starts one process per case, in the caller's current directory.
The process reads one UTF-8 JSON object from stdin, followed by a newline:

```json
{"schema_version":1,"skill":{"text":"...","sha256":"...","files_sha256":{},"snapshot_sha256":"...","version":null},"case":{"id":"receipt","input":{},"source":"synthetic","metadata":{},"checks":[]}}
```

Write exactly one result object to stdout, in the per-case import format.
Its `case_id` must match the requested case. Write diagnostics to stderr.
Exit zero for a valid result. A nonzero exit, timeout, oversized output, or invalid
result creates an error case. It never creates a pass.

The default timeout is 30 seconds per case. The maximum is 300 seconds.
The tool bounds combined stdout and stderr to 256 KiB per process. Stored stderr
is at most its first 4 KiB, with a truncation flag. Runner diagnostics occupy
reserved `adapter_*` metadata fields. Oversized combined metadata becomes an
error result. The tool kills the process group after completion or timeout.
Code that escapes the process group is outside this safety limit.

An adapter must invoke the agent itself. This tool does not interpret a skill,
follow bundled scripts, or supply referenced asset contents. The snapshot records
asset hashes. A `SKILL.md` file snapshots that file only. A folder snapshots all
regular files recursively. Symlinks are not supported.

## Reports, comparison, and CI

<!-- Report fields, case matching, and exit codes from core.py and cli.py -->
Reports include total cases, separate automated and human counts, reviewed
counts, criterion denominators, failure categories, and metadata slices.
Category counts use human-failed cases as their denominator. Categories can
overlap. Unreviewed cases never enter the human pass/fail denominator.
Criterion IDs identify user-defined criteria across cases. Reuse an ID only for
the same criterion. Each criterion denominator includes only its configured cases.

Every run records a generated or supplied run ID, save time, skill content hash,
optional skill version, file manifest hash, dataset hash, case hashes, and metadata.
Command runs also record executable basename, argv hash, timeout, and output limit.
The full argv is not stored. Keep the adapter code and non-secret configuration
under your own version control. External service state is not reproducible here.

The case hash covers its ID, input, checks, source, and metadata after defaults.
Comparison matches an ID only when its case hash also matches. Changed cases and
unmatched IDs appear separately. No comparison silently treats new data as an
improvement. Case transitions and criterion changes both appear in the result.
Human labels stay attached to their original run. Comparison uses automated checks.

| Command | Exit status |
| --- | --- |
| `run`, `import`, `check` | `0`: all cases pass. `1`: at least one failure or error. `3`: unchecked cases without failures. |
| `harbor run`, `harbor import` | `0`: variants pass. `1`: a variant fails or any condition has an error. A valid baseline failure alone does not fail the command. |
| `harbor plan`, `harbor init` | `0`: preparation completed without execution. |
| `compare --ci` | `1`: a case or criterion regressed from pass to fail/error. `3`: changed data, no matches, or unchecked matched cases. Otherwise `0`. |
| `report`, `labels`, `compare` without `--ci`, `calibrate` | `0`: diagnostic command completed. This does not certify quality. |
| Any command | `2`: invalid input, conflicting edit, or local operation error. `130`: interrupted. |

For CI, use both an absolute check and a comparison:

```sh
uv run --locked skill-eval check candidate
uv run --locked skill-eval compare baseline candidate --ci
```

An unchanged known failure is not a new regression. The absolute check still
fails it. Review unmatched data before you accept any comparison.

## Supplied judge calibration

<!-- Calibration input and math from calibrate in skill_eval/core.py -->
This command reads supplied human labels and judge predictions for one criterion.
It does not call a model, change human labels, or automatically validate a judge.

```sh
uv run --locked skill-eval calibrate skill_eval/demo_data/calibration-human.json \
  skill_eval/demo_data/calibration-judge.json --split dev
```

These fixtures are synthetic, including the illustrative human labels. The dev
example has one true pass and one false pass: TPR is 1 and TNR is 0.
It is a format demo, not calibration evidence.

The human file has `schema_version`, `criterion`, and a `labels` list.
Each label has `case_id`, `case_sha256`, `split`, and `verdict` (`pass` or `fail`).
The prediction file has `schema_version`, the same `criterion`, `judge`,
`prompt_sha256`, and a `predictions` list. Each prediction has `case_id`,
`case_sha256`, and `verdict` (`pass`, `fail`, `error`, or `unchecked`).

Supply a pinned judge version and its prompt SHA-256. Use the same case-content
fingerprint in both files. Generate fingerprints consistently from full evaluation
examples. Do not use an ID-only hash. Preserve hashes for copied examples across
splits so the tool can detect duplicate content.

Each case and content fingerprint can occur only once in the human file.
Predictions must match known IDs and fingerprints. Duplicate predictions are
errors. The selected split is `train`, `dev` (default), or `test`.

The report shows confusion counts, sample sizes, disagreements, missing
predictions, errors, unchecked predictions, and these paired diagnostic rates:

- TPR = true passes / valid paired human passes.
- TNR = true fails / valid paired human fails.

Missing, error, and unchecked predictions do not enter either rate denominator.
Their counts remain visible. A class with no valid pairs has an undefined rate
(`null`), not zero or one. Small samples give uncertain rates. The command makes
no confidence, production prevalence, or bias-correction claim.

Keep training examples separate from dev and test examples. Refine the judge on
dev only. Freeze the judge before a held-out test. Do not refine on test
results or present dev results as final validation. The tool cannot verify prompt
contents, semantically duplicate examples, label quality, or independence.
Outputs remain `unvalidated_diagnostic` until an external validation process
establishes fitness for the specific criterion and data.

## Local storage and privacy

<!-- Storage paths and bounds from Store in skill_eval/core.py -->
The default store is `.skill-eval/`. To change it, put `--store PATH` before the
subcommand. A run lives in `runs/RUN_ID/run.json` within that store.
Review labels live in `reviews.sqlite3`. Run artifacts are immutable through this
tool. Writes use an exclusive run directory and a complete file before publication.
SQLite transactions and expected revisions protect labels from partial or stale edits.
An interrupted command can leave an incomplete reserved directory. Use a new run ID.

For a complete local backup, stop review and copy the whole store. The tool has
no upload or automatic redaction. Inputs, skill text, results, stderr, metadata,
and notes can contain secrets. Inspect data before you share any store or report.
Files are not encrypted. Other processes with your user permissions can read them.

The repository ignores local data by default. Only source, tests, documentation,
CI, and explicitly synthetic bundled fixtures are allowed by the root ignore file.
Do not put private fixtures inside source or test directories. Git ignore rules
are not a secret scanner.

The review server binds only to `127.0.0.1`. It accepts the exact host and protects
mutations with an origin check and a random token. HTTP routes cannot execute
commands or read arbitrary files. Responses prohibit external content and framing.
Do not expose the server through a proxy, tunnel, or shared host. This is a
single-user local tool, not an authenticated multi-user service.

Limits: 1,000 cases per dataset, 100 checks per case, 16 MiB per input JSON or run
artifact, 256 KiB per input value, output string, or visible-step collection,
and 32 KiB per metadata object. Skill folders permit at most 256 entries and
2 MiB total content. Use smaller batches for large traces.

## Tests and supported scope

<!-- Test commands matching tests/ and .github/workflows/tests.yml -->
```sh
uv run --locked python -W error::ResourceWarning -m unittest discover -s tests -v
```

Tests cover the no-key CLI path, checks, reports, comparison, calibration math,
malformed input, runner failures and timeouts, output bounds, persistence,
concurrent label edits, path restrictions, and cross-origin HTTP safety.
CI runs the standard-library suite and the Docker-free demo on Python 3.11 and 3.14.
A separate CI job runs the synthetic Harbor oracle without a model. To run that
Docker test locally, opt in explicitly:

```sh
SKILL_EVAL_TRUST_DOCKER=1 uv run --locked python -m tests.harbor_docker
```

<!-- Browser dependency group from pyproject.toml and commands from tests/browser_*.py -->
An optional Playwright test covers review, reload, shortcuts, undo, stale edits,
safe text rendering, and narrow-screen layout. It writes only synthetic screenshots
to the ignored `.browser-artifacts/` directory.

```sh
uv sync --locked --group browser
uv run --locked --group browser playwright install chromium
uv run --locked --group browser python -m tests.browser_review
uv run --locked --group browser python -m tests.browser_capture
uv run --locked --group browser python -m tests.browser_qualification
SKILL_EVAL_BROWSER_CHANNEL=chromium uv run --locked --group browser python -m tests.browser_replay
uv run --locked --group browser python -m tests.browser_exact_review
```

For an existing Chrome installation, omit the browser download and use
`SKILL_EVAL_BROWSER_CHANNEL=chrome uv run --locked --group browser python -m tests.browser_review`.
Use the same channel setting for `tests.browser_capture`. That check covers
preview, redaction, removal, approval, reload, CLI retrieval, safe text, and mobile
layout with synthetic events only. The optional `browser` dependency group
contains Playwright. The application does not need it. The exact-review check
covers numeric evidence in replay, comparison, and repeat views. It checks saved
decisions and reloads without a model or Docker.

Replay's focused checks use synthetic inputs and an executable fake Harbor through
the real bounded subprocess. They never invoke Harbor, Docker, providers, or auth:

```sh
uv run --locked python -m unittest tests.test_replay.ReplayTests tests.test_harbor tests.test_qualification tests.test_http
```

`tests.browser_replay` uses the same fake backend. It checks passive readiness,
one-trial plan inspection, the collected artifact and original criterion, human
label persistence, and mobile layout. It needs Chromium or Chrome, not Docker or a model.

Deferred: hosted storage, rich media, native trajectory import, multi-step task
comparisons, automatic sampling, judge-prompt editing, multiple reviewers,
statistical production estimates, encrypted storage, and Windows command execution.
The current JSON contract is version 1. There is no migration system yet.
