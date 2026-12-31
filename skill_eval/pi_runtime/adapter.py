"""Loaded only inside the version-pinned Harbor tool environment."""

import json
import os
import re
import shlex
import tempfile
from importlib import import_module
from pathlib import Path

Pi = import_module("harbor.agents.installed.pi").Pi
node_install = import_module("harbor.agents.installed.node_install").nvm_node_install_snippet
docker = import_module("harbor.environments.docker.docker")

PI_PACKAGE = "@earendil-works/pi-coding-agent"
PI_VERSION = "1.7.0"


class ScopedDockerEnvironment(docker.DockerEnvironment):
    async def start(self, force_build):
        private_root = Path(os.environ["SKILL_EVAL_PI_AUTH_FILE"]).parent
        ownership = json.dumps({
            "project": docker._sanitize_docker_compose_project_name(self.session_id),
            "directory": str(self.environment_dir.resolve().absolute()),
        })
        # Close the host-private journal before Docker can create any resources.
        descriptor = os.open(private_root / "containers.jsonl", os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a+", encoding="utf-8") as journal:
            os.fchmod(journal.fileno(), 0o600)
            journal.seek(0)
            if ownership not in journal.read().splitlines():
                journal.write(ownership + "\n")
        await super().start(force_build=force_build)


class ScopedPi(Pi):
    async def install(self, environment):
        probe = await environment.exec(command=". ~/.nvm/nvm.sh 2>/dev/null; pi --version")
        if probe.return_code == 0 and probe.stdout.strip() == PI_VERSION:
            return
        await self.exec_as_root(environment, command="apt-get update && apt-get install -y curl", env={"DEBIAN_FRONTEND": "noninteractive"})
        await self.exec_as_agent(environment, command="set -euo pipefail; " + node_install(24) +
                                 f" && npm install -g {PI_PACKAGE}@{PI_VERSION}")

    async def run(self, instruction, environment, context):
        if not self.model_name or not self.model_name.startswith("openai-codex/"):
            raise ValueError("Scoped Pi OAuth supports only the selected openai-codex provider.")
        host_auth = Path(os.environ["SKILL_EVAL_PI_AUTH_FILE"])
        private_root = host_auth.parent
        bootstrap = Path(__file__).with_name("session.mjs")
        with tempfile.TemporaryDirectory(dir=private_root, prefix="trial-") as temporary:
            host_instruction = Path(temporary) / "instruction.txt"
            host_instruction.write_text(instruction, encoding="utf-8")
            container_root = "/tmp/skill-eval-pi-" + Path(temporary).name  # noqa: S108 - Guest mkdir is exclusive and mode 0700.
            await self.exec_as_agent(environment, command=f"mkdir -m 700 {shlex.quote(container_root)}")
            request = container_root + "/request.json"
            prompt = container_root + "/instruction.txt"
            script = container_root + "/session.mjs"
            try:
                await environment.upload_file(source_path=host_auth, target_path=request)
                await environment.upload_file(source_path=host_instruction, target_path=prompt)
                await environment.upload_file(source_path=bootstrap, target_path=script)
                user = environment.default_user
                if user is not None:
                    await self.exec_as_root(environment, command="chown --no-dereference " + shlex.quote(str(user)) + " " + shlex.quote(request))
                await self.exec_as_agent(environment, command=f"chmod 600 {shlex.quote(request)}")
                skills = self.skills_dir or "-"
                discovery = os.environ.get("SKILL_EVAL_DISCOVERY")
                isolation = ""
                arguments = [script, request, prompt, skills, "/logs/agent/pi-summary.json"]
                if discovery is not None:
                    selected = json.loads(discovery)
                    if (set(selected) != {"mode", "control", "name"} or selected["mode"] not in ("baseline", "natural", "forced")
                            or selected["control"] not in ("relevant", "irrelevant") or not isinstance(selected["name"], str)
                            or len(selected["name"]) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", selected["name"])):
                        raise ValueError("Invalid installed discovery condition.")
                    home = container_root + "/home"
                    install = "mkdir -m 700 " + shlex.quote(home)
                    if selected["mode"] == "baseline":
                        if skills != "-":
                            raise ValueError("Discovery baseline cannot have a skill.")
                    else:
                        if skills == "-":
                            raise ValueError("Missing installed discovery skill.")
                        target = home + "/agent/skills/" + selected["name"]
                        install += " && mkdir -p -m 700 " + shlex.quote(target) + " && cp -a -- " + shlex.quote(skills + "/.") + " " + shlex.quote(target)
                        arguments[3] = target
                    installed = await self.exec_as_agent(environment, command=install)
                    if installed.return_code != 0:
                        raise ValueError("Installed discovery setup failed.")
                    isolation = "export HOME=" + shlex.quote(home) + "; "
                    arguments.append(discovery)
                command = (". ~/.nvm/nvm.sh; export SKILL_EVAL_PI_SDK=\"$(npm root -g)/" + PI_PACKAGE + "/dist/index.js\"; "
                           + isolation + "timeout --kill-after=5s 90s node " + " ".join(shlex.quote(value) for value in arguments))
                await self.exec_as_agent(environment, command=command)
            finally:
                # This directory belongs to this trial. The process has already ended or the sandbox is stopping.
                await environment.exec(command="rm -rf -- " + shlex.quote(container_root))
            if not environment.capabilities.mounted:
                await environment.download_file(source_path="/logs/agent/pi-summary.json", target_path=self.logs_dir / "pi-summary.json")

    def populate_context_post_run(self, context):
        summary = self.logs_dir / "pi-summary.json"
        if not summary.is_file():
            return
        try:
            data = json.loads(summary.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("Invalid Pi execution summary.") from None
        context.n_input_tokens = data["input_tokens"] + data["cache_tokens"]
        context.n_output_tokens = data["output_tokens"]
        context.n_cache_tokens = data["cache_tokens"]
        context.cost_usd = data["cost_usd"] or None
        context.metadata = {"pi": data}
