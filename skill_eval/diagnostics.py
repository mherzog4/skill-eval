"""Closed diagnostic vocabulary. Never use exception messages as evidence or advice."""

from .core import Invalid

# Code -> phase, category, detail, next step. Human labels remain separate.
DIAGNOSTICS = {
    "not_started": ("scheduling", "not_started", "This condition was not started after an earlier condition error.",
                    "Resolve the earlier error and approve a fresh experiment. Earlier conditions may have made model calls."),
    "condition_timeout": ("condition_execution", "condition_timeout", "The Harbor command exceeded its condition time limit.",
                          "Inspect the owned job resources and time limit before a fresh approved attempt. The agent phase is unknown."),
    "command_start_failed": ("environment_setup", "command_start_failed", "The Harbor command could not start.",
                             "Check uv, the pinned Harbor installation, and local permissions."),
    "command_failed": ("unknown", "command_failed", "The Harbor command exited unsuccessfully; its phase is unknown.",
                       "Inspect the local job safely before approving a fresh attempt."),
    "output_limit": ("condition_execution", "command_output_limit", "The Harbor command exceeded its output limit.",
                     "Reduce command logging and inspect owned resources before a fresh approved attempt."),
    "cleanup_unconfirmed": ("cleanup", "cleanup_unconfirmed", "Cleanup of recorded owned resources was not confirmed.",
                            "Inspect only this job's owned resources before retrying. SIGKILL and power loss can prevent cleanup."),
    "access_expired": ("authentication", "access_expired",
                       "The affected condition did not complete because its access handoff expired. Earlier conditions may have made model calls.",
                       "Check the login, then start a fresh approved attempt. Access lifetime is not extended automatically."),
    "discovery_unavailable": ("readiness", "installed_skill_unavailable",
                              "The selected installed skill was missing, invalid, non-invokable, or not uniquely discovered and listed. No task outcome is established.",
                              "Check the selected skill and isolated installation before a fresh approved schedule. Do not substitute an empty treatment."),
    "ready": ("readiness", "check_passed", "The approved readiness check completed.",
              "Review the plan before approving a run. Readiness does not guarantee task completion."),
    "auth_unavailable": ("authentication", "access_unavailable", "Access could not be prepared for this condition.",
                         "Check the selected Pi login and model, then approve a fresh attempt."),
    "setup_failed": ("environment_setup", "setup_failed", "The environment or agent setup did not complete.",
                     "Check Docker, the task image, and agent installation. Start a fresh approved attempt."),
    "agent_timeout": ("agent_execution", "agent_timeout", "The agent exceeded its execution limit.",
                      "Check the task scope and agent time limit before a fresh approved attempt."),
    "invalid_reward": ("grading", "invalid_verifier_reward", "The verifier did not return the configured binary reward.",
                       "Fix the verifier to return numeric 0 or 1 for the configured reward key."),
    "unknown": ("unknown", "insufficient_evidence", "The recorded evidence does not identify a phase.",
                "Inspect the local job safely. Start a fresh approved attempt if more evidence is needed."),
    "missing_output": ("output_collection", "missing_declared_output", "The declared output file was not collected.",
                       "Check the declared artifact path and task output writer, then start a fresh approved attempt."),
}


# Exact types from Harbor v0.18.0; generic RuntimeError/TimeoutError cannot identify a phase.
NATIVE_EXCEPTIONS = {
    "EnvironmentStartTimeoutError": "setup_failed", "AgentSetupTimeoutError": "setup_failed",
    "AgentTimeoutError": "agent_timeout", "VerifierTimeoutError": "invalid_reward",
    "RewardFileNotFoundError": "invalid_reward", "RewardFileEmptyError": "invalid_reward",
    "VerifierOutputParseError": "invalid_reward", "AddTestsDirError": "invalid_reward",
    "DownloadVerifierDirError": "invalid_reward",
}


class DiagnosticError(Invalid):
    def __init__(self, code):
        self.code = code
        super().__init__(diagnostic(code)["detail"])


def diagnostic(code):
    phase, category, detail, next_step = DIAGNOSTICS.get(code, DIAGNOSTICS["unknown"])
    return {"phase": phase, "category": category, "detail": detail, "next_step": next_step}


def process_failure(message):
    if message == "Cannot start the command.":
        return "command_start_failed"
    if message == "Command exceeded its timeout.":
        return "condition_timeout"
    if message == "Command output exceeded 256 KiB across stdout and stderr.":
        return "output_limit"
    # Exit status is generated by our runner, not copied from provider output.
    import re
    if isinstance(message, str) and re.fullmatch(r"Command exited with status -?\d+\.", message):
        return "command_failed"
    return "unknown"


def for_record(record):
    evidence = record["result"].get("metadata", {}).get("diagnostic", {})
    code = evidence.get("code") if isinstance(evidence, dict) else None
    return diagnostic(code if isinstance(code, str) else "unknown")


def safe_native(native):
    """Keep import evidence, not Harbor's arbitrary errors, environment, or trace fields."""
    if not isinstance(native, dict):
        raise Invalid("Invalid native result.")
    def strings(value, keys, nullable=()):
        # False retains invalid evidence without creating a valid string, null, or skill list.
        return {key: value[key] if isinstance(value[key], str) or (key in nullable and value[key] is None) else False
                for key in keys if key in value}

    kept = strings(native, ("task_name", "trial_name", "started_at", "finished_at"), ("started_at", "finished_at"))
    if "reward_valid" in native:
        kept["reward_valid"] = native["reward_valid"] if type(native["reward_valid"]) is bool else False
    if "exception_info" in native:
        exception = native["exception_info"]
        kind = exception.get("exception_type") if isinstance(exception, dict) else None
        kept["exception_info"] = None if exception is None else {"exception_type": kind if isinstance(kind, str) and kind in NATIVE_EXCEPTIONS else "UnknownError"}
    config = native.get("config")
    if isinstance(config, dict):
        kept["config"] = {}
        for section, keys in (("task", ("path",)), ("agent", ("name", "import_path", "model_name"))):
            value = config.get(section)
            kept["config"][section] = strings(value, keys, ("name", "import_path", "model_name")) if isinstance(value, dict) else False
            if section == "agent" and isinstance(value, dict) and "skills" in value:
                skills = value["skills"]
                kept["config"][section]["skills"] = skills if isinstance(skills, list) and all(isinstance(path, str) for path in skills) else False
    elif "config" in native:
        kept["config"] = False
    verifier = native.get("verifier_result")
    rewards = verifier.get("rewards") if isinstance(verifier, dict) else None
    if isinstance(rewards, dict):
        kept["verifier_result"] = {"rewards": {key: value if type(value) in (int, float) and value in (0, 1) else None
                                                for key, value in rewards.items()}}
    info = native.get("agent_info")
    if isinstance(info, dict):
        kept["agent_info"] = strings(info, ("name", "version"))
        if "model_info" in info:
            model = info["model_info"]
            kept["agent_info"]["model_info"] = (strings(model, ("name", "provider"), ("name", "provider"))
                                                 if isinstance(model, dict) else None if model is None else [])
    elif info is not None:
        kept["agent_info"] = []  # Preserve invalid evidence; removing it could create a pass.
    context = native.get("agent_result")
    if isinstance(context, dict):
        from .harbor import pi_summary
        try:
            summary = pi_summary(native)
        except DiagnosticError as exc:
            summary = {"failure_code": exc.code}
        except Invalid:
            summary = {"failure_code": "invalid_summary"}
        kept["agent_result"] = {"metadata": {"pi": summary}}
    return kept


def error_result(case_id, code):
    from .core import result
    return result({"case_id": case_id, "status": "error", "error": diagnostic(code)["detail"],
                   "metadata": {"diagnostic": {"code": code}}})
