# skill-eval

Evaluate what an agent did with a skill. Import visible traces, review failures,
add precise checks, and compare the next run. All data stays in local files.

This first version uses Python and its standard library. It has no accounts,
telemetry, model integration, API-key requirement, or runtime dependencies.
A successful check covers one criterion. It does not certify a skill.

## Start and demo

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

### Deterministic checks

<!-- Check kinds and status rules from validate_check and evaluate in skill_eval/core.py -->
| Kind | Required configuration | Pass condition |
| --- | --- | --- |
| `contains` | `id`, `kind`, `text` | Output contains the exact, case-sensitive, nonempty text. |
| `not_contains` | `id`, `kind`, `text` | Output does not contain that text. |
| `json_equals` | `id`, `kind`, `path`, `value` | Output parses as JSON, and the value at the path equals the expected JSON value. |
| `tool_called` | `id`, `kind`, `tool` | A visible call names that tool and has no `error` field. |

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
These checks do not need model-judge calibration. Unit tests verify their behavior.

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
CI runs the standard-library suite and the no-key demo on Python 3.11 and 3.14.

<!-- Browser dependency group from pyproject.toml and commands from tests/browser_review.py -->
An optional Playwright test covers review, reload, shortcuts, undo, stale edits,
safe text rendering, and narrow-screen layout. It writes only synthetic screenshots
to the ignored `.browser-artifacts/` directory.

```sh
uv sync --locked --group browser
uv run --locked --group browser playwright install chromium --only-shell
uv run --locked --group browser python -m tests.browser_review
```

For an existing Chrome installation, omit the browser download and use
`SKILL_EVAL_BROWSER_CHANNEL=chrome uv run --locked --group browser python -m tests.browser_review`.
The optional `browser` dependency group contains Playwright. The application does
not need it.

Deferred: model providers, hosted storage, rich media, arbitrary evaluator code,
judge-prompt editing, automatic sampling, multiple reviewers, statistical
production estimates, encrypted storage, and Windows command execution.
The current JSON contract is version 1. There is no migration system yet.
