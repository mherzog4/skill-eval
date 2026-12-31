"""Explicit installed-skill conditions; execution remains in the repeat scheduler."""

import re

from .core import require, shape

OBSERVATION_LIMIT = ("Discovery and listing are SDK metadata, not activation. Only successful read-tool access is observed; "
                     "Bash and other access are not observed. Empty or absent reads mean UNKNOWN, not unused. "
                     "Reads and forced context do not prove use or causation. Activation is diagnostic, separate from the approved artifact check.")


def contract(value):
    shape(value, ("mode", "control", "name"))
    require(value["mode"] in ("baseline", "natural", "forced"), "Choose baseline, natural, or forced discovery mode.")
    require(value["control"] in ("relevant", "irrelevant"), "Declare a relevant or irrelevant request control; do not infer it from skill text.")
    name = value["name"]
    require(isinstance(name, str) and len(name) <= 64 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name), "Invalid installed skill name.")
    return {**value, "label": "DIAGNOSTIC forced full-body context" if value["mode"] == "forced" else value["mode"],
            "installation": f"isolated-agentDir/skills/{name}/SKILL.md" if value["mode"] != "baseline" else None,
            "pi_version": "1.7.0", "node_major": 24, "thinking": "low", "tools": ["read", "bash", "edit", "write"],
            "session_storage": "in-memory", "timeout_seconds": 90,
            "settings": {"storage": "in-memory", "projectTrusted": False, "compaction": {"enabled": False},
                         "retry": {"enabled": False, "maxRetries": 0, "provider": {"maxRetries": 0}}, "cacheWarming": "off",
                         "packages": [], "additional_paths": []},
            "isolation": "fresh HOME before Node startup; controlled workspace; no inherited host resources",
            "loader": "DefaultResourceLoader; reload; skills enabled; extensions/prompts/themes/context disabled",
            "observation_limit": OBSERVATION_LIMIT}


def validate_observation(value, reads, selected=None, skill=None):
    shape(value, ("mode", "discovered_paths", "listed_paths", "forced_context"))
    require(value["mode"] in ("baseline", "natural", "forced") and type(value["forced_context"]) is bool and
            value["forced_context"] == (value["mode"] == "forced"), "Invalid discovery mode or forced context evidence.")
    for key in ("discovered_paths", "listed_paths"):
        paths = value[key]
        require(isinstance(paths, list) and len(paths) <= 1 and all(isinstance(path, str) and
                re.fullmatch(r"/skill-eval-installed/skills/[a-z0-9]+(?:-[a-z0-9]+)*/SKILL.md", path) and len(path.split("/")[3]) <= 64 for path in paths),
                "Invalid normalized discovery paths.")
    expected = [] if value["mode"] == "baseline" else value["discovered_paths"]
    require(value["discovered_paths"] == expected and value["listed_paths"] == expected and
            (bool(expected) if value["mode"] != "baseline" else not reads), "Incomplete discovery readiness evidence.")
    if expected:
        require(all(path.startswith(expected[0].removesuffix("SKILL.md")) for path in reads), "Read path does not match discovery.")
    if selected is not None:
        paths = [] if selected["mode"] == "baseline" else [f'/skill-eval-installed/skills/{selected["name"]}/SKILL.md']
        require(value["mode"] == selected["mode"] and expected == paths, "Discovery does not match the selected installation.")
        root = f'/skill-eval-installed/skills/{selected["name"]}/'
        require(all(path.startswith(root) and skill is not None and path[len(root):] in skill["files_sha256"] for path in reads),
                "Read observation is outside the selected snapshot.")


def schedule(views):
    conditions = [view["plan"]["replay"]["readiness"].get("discovery") for view in views]
    if not any(value is not None for value in conditions):
        return None
    require(all(value is not None for value in conditions), "Do not mix discovery and injected conditions in a schedule.")
    treatments = [value for value in conditions if value["mode"] != "baseline"]
    modes = {value["mode"] for value in treatments}
    require(len(modes) == 1, "Forced DIAGNOSTIC and natural conditions require separate explicit schedules and budgets.")
    controls = list(dict.fromkeys(value["control"] for value in treatments))
    mode = treatments[0]["mode"]
    require(mode == "forced" or set(controls) == {"relevant", "irrelevant"},
            "Natural discovery needs both relevant and irrelevant-request controls in the approved bounded schedule.")
    require(len({value["name"] for value in conditions}) == 1, "Select one installed skill identity per discovery schedule.")
    plans = [view["plan"] for view in views]
    settings = ("agent", "model", "job_timeout", "pi_oauth", "harbor_version")
    require(all(all(plan.get(key) == plans[0].get(key) for key in settings) for plan in plans),
            "Keep the same agent, model, timeout and versions across discovery controls.")
    skills = [plan["conditions"][0] for plan in plans if plan["conditions"][0]["skill"] is not None]
    require(all(value["skill"] == skills[0]["skill"] and value["skill_executable_files"] == skills[0]["skill_executable_files"] for value in skills),
            "Keep the same selected skill snapshot and modes across discovery controls.")
    return {"label": "DIAGNOSTIC forced full-body context" if mode == "forced" else "natural installed discovery",
            "controls": controls, "observation_limit": OBSERVATION_LIMIT}


def validate_skill(blobs, name):
    # shortcut: passive checks accept scalar frontmatter only; add a reviewed YAML parser if richer metadata is needed.
    raw = blobs["SKILL.md"][0].decode("utf-8")
    lines = raw.splitlines()
    require(lines and lines[0] == "---" and "---" in lines[1:], "Installed skill needs scalar YAML frontmatter.")
    fields = {}
    for line in lines[1:lines.index("---", 1)]:
        if not line.strip() or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z][a-z-]*): ([^\r\n]+)", line)
        require(match is not None, "Only single-line scalar skill frontmatter is supported for passive readiness.")
        assert match is not None
        key, value = match.groups()
        require(key not in fields and value.strip() and ": " not in value and not any(c in value for c in "{}[]&*!|>\"'`#\0"),
                "Invalid or unsupported scalar skill frontmatter.")
        fields[key] = value.strip()
    require(fields.get("name") == name, "Selected skill name must match the installed directory name.")
    description = fields.get("description", "")
    require(0 < len(description) <= 1024 and re.match(r"[A-Za-z]", description) is not None and
            description.lower() not in ("true", "false", "null", "yes", "no", "on", "off"),
            "Installed skill needs a plain-text description of at most 1024 characters, not a YAML number, boolean or null.")
    require(fields.get("disable-model-invocation", "false") == "false", "Selected skill must permit model invocation.")
    require("SKILL.md" in blobs and not any(key != "SKILL.md" and key.endswith("/SKILL.md") for key in blobs),
            "Select exactly one installed skill with its references.")
