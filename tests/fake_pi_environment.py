"""Executable fake Harbor environment. Records adapter commands but never executes guest code."""

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace


class FakePi:
    async def exec_as_agent(self, environment, **options):
        return await environment.exec(**options)

    exec_as_root = exec_as_agent


for name, attributes in (
    ("harbor.agents.installed.pi", {"Pi": FakePi}),
    ("harbor.agents.installed.node_install", {"nvm_node_install_snippet": lambda _version: "FAKE_INSTALL_NEVER_RUN"}),
    ("harbor.environments.docker.docker", {"DockerEnvironment": object,
                                         "_sanitize_docker_compose_project_name": lambda _name: "synthetic-owned"}),
):
    fake = ModuleType(name)
    fake.__dict__.update(attributes)
    sys.modules[name] = fake


class FakeEnvironment:
    session_id = "synthetic-owned"
    environment_dir = Path(sys.argv[2])
    default_user = None
    capabilities = SimpleNamespace(mounted=True)

    async def exec(self, command, **_options):
        print(json.dumps({"command": command}))
        return SimpleNamespace(return_code=0, stdout="", stderr="")

    async def upload_file(self, source_path, target_path):
        assert Path(source_path).is_file()
        print(json.dumps({"upload": Path(source_path).name, "target": target_path}))


spec = importlib.util.spec_from_file_location("synthetic_adapter", sys.argv[1])
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
agent = module.ScopedPi()
agent.model_name = "openai-codex/synthetic"
agent.skills_dir = None if json.loads(os.environ["SKILL_EVAL_DISCOVERY"])["mode"] == "baseline" else "/harbor/skills/selected-skill"
agent.logs_dir = Path(sys.argv[2])
asyncio.run(agent.run("Synthetic task", FakeEnvironment(), None))
