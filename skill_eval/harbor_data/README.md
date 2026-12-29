# Synthetic Harbor 0.18.0 demo

All fixtures, including the scripted oracle, are synthetic. This benchmark
checks skill injection, output collection, and verification. It does not measure
model quality or prove that a model benefits from a skill.

<!-- Fixture contract from tasks/format-item/ and skills/demo-helper/SKILL.md -->
The Docker image does not contain the skill. Harbor 0.18.0 injects job skills
under `/harbor/skills`. The scripted oracle reads the prefix from
`/harbor/skills/demo-helper/SKILL.md`. Without that file, it writes only the item.
The scripts use Bash and the Python standard library. They make no model or
network calls. The first Docker image build can download the base image.

Expected outcomes:

- Baseline: `answer.txt` contains `widget` and one newline. The reward is 0.
- Injected skill: `answer.txt` contains `DEMO: widget` and one newline. The reward is 1.

The verifier compares exact bytes and writes `/logs/verifier/reward.json`.
The declared output copies `/app/answer.txt` to `answer.txt`.

See the root README for the `uv run --locked skill-eval harbor` commands.
