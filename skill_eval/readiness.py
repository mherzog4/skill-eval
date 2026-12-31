"""Readiness is passive unless the caller explicitly approves active checks."""

from .core import Invalid
from .diagnostics import DiagnosticError, diagnostic
from .harbor import load_plan, verify_snapshots


def inspect_readiness(store, experiment_id, approved, process):
    plan = load_plan(store, experiment_id)
    verify_snapshots(store, plan)
    checks = [{"name": "docker", "status": "unknown", "diagnostic": diagnostic("unknown")}]
    if approved:
        completed = process(["docker", "info", "--format", "{{.ServerVersion}}"], b"", 15)
        ok = completed["error"] is None
        checks[0] = {"name": "docker", "status": "pass" if ok else "error",
                     "diagnostic": diagnostic("ready" if ok else "setup_failed")}
    if plan.get("pi_oauth"):
        check = {"name": "pi_access", "status": "unknown", "diagnostic": diagnostic("unknown")}
        if approved:
            from .pi_oauth import scoped_pi
            try:
                with scoped_pi(plan["model"]):
                    check.update(status="pass", diagnostic=diagnostic("ready"))
            except DiagnosticError as exc:
                check.update(status="error", diagnostic=diagnostic(exc.code))
            except (Invalid, OSError, ValueError):
                check.update(status="error", diagnostic=diagnostic("auth_unavailable"))
        checks.append(check)
    elif plan["agent"] not in ("oracle", "nop"):
        checks.append({"name": "provider_access", "status": "unknown", "diagnostic": diagnostic("unknown")})
    return {"experiment_id": experiment_id, "active_checks_approved": approved, "checks": checks,
            "note": "No task or model call was made by readiness. Checks do not guarantee a later run. Provider access for native Harbor agents is not probed."}
