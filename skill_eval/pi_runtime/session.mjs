// Explicit injection is legacy. Installed discovery uses the SDK's default loader in a fresh HOME.
import { lstat, opendir, readFile, unlink, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const summary = { ok: false, input_tokens: 0, output_tokens: 0, cache_tokens: 0, cost_usd: 0,
  skill_files_read: [], tool_calls: {}, stop_reason: "error", thinking: "low" };
let session;
function accessExpired() {
  summary.failure_code = "access_expired";
  throw new Error("Access lease expired");
}
try {
  const [requestPath, instructionPath, skillsPath] = process.argv.slice(2);
  const request = JSON.parse(await readFile(requestPath, "utf8"));
  await unlink(requestPath);
  const [provider, ...modelParts] = request.model.split("/");
  if (provider !== "openai-codex") throw new Error("Unsupported provider");
  if (!Number.isFinite(request.expires) || request.expires < Date.now() + 5 * 60 * 1000) accessExpired();
  const sdk = await import(pathToFileURL(process.env.SKILL_EVAL_PI_SDK).href);
  const credential = { type: "oauth", access: request.auth.apiKey, refresh: "", expires: request.expires };
  // This read-only store has one access token and no refresh credential or file backing.
  const credentials = {
    read: async (id) => id === provider ? credential : undefined,
    list: async () => [{ providerId: provider, type: "oauth" }],
    modify: async (id, fn) => {
      if (id !== provider) return undefined;
      if (Date.now() + 5 * 60 * 1000 >= credential.expires) accessExpired();
      await fn(credential);
      return credential;
    },
    delete: async () => { throw new Error("Read-only credentials"); }
  };
  const runtime = await sdk.ModelRuntime.create({ credentials, modelsPath: null, allowModelNetwork: false });
  if (request.auth.headers || request.auth.baseUrl) runtime.registerProvider(provider, {
    ...(request.auth.headers ? { headers: request.auth.headers } : {}),
    ...(request.auth.baseUrl ? { baseUrl: request.auth.baseUrl } : {})
  });
  const model = runtime.getModel(provider, modelParts.join("/"));
  if (!model) throw new Error("Model unavailable");
  const discovery = process.argv[6] ? JSON.parse(process.argv[6]) : null;
  const cwd = process.cwd();
  const agentDir = discovery ? join(dirname(requestPath), "home", "agent") : join(dirname(requestPath), "empty-agent");
  const settingsManager = discovery
    ? sdk.SettingsManager.inMemory({ compaction: { enabled: false }, retry: { enabled: false, maxRetries: 0, provider: { maxRetries: 0 } }, cacheWarming: "off" }, { projectTrusted: false })
    : sdk.SettingsManager.inMemory({ compaction: { enabled: false }, retry: { enabled: false, maxRetries: 0 } });
  let resourceLoader, skillRoot, expectedSkill, installedSkillFiles;
  function discoveryUnavailable() {
    summary.failure_code = "discovery_unavailable";
    throw new Error("Installed discovery readiness failed");
  }
  if (discovery) {
    if (!["baseline", "natural", "forced"].includes(discovery.mode) ||
        typeof discovery.name !== "string" || discovery.name.length > 64 ||
        !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(discovery.name) ||
        process.env.HOME !== join(dirname(requestPath), "home")) discoveryUnavailable();
    skillRoot = join(agentDir, "skills", discovery.name);
    expectedSkill = join(skillRoot, "SKILL.md");
    if (discovery.mode !== "baseline") {
      installedSkillFiles = new Set();
      if (!(await lstat(skillRoot)).isDirectory()) discoveryUnavailable();
      const directories = [skillRoot];
      let entries = 0;
      while (directories.length) {
        const directory = directories.pop();
        for await (const entry of await opendir(directory)) {
          if (++entries > 256) discoveryUnavailable();
          const path = join(directory, entry.name);
          if (entry.isDirectory()) directories.push(path);
          else if (entry.isFile()) installedSkillFiles.add(path);
        }
      }
    }
    resourceLoader = new sdk.DefaultResourceLoader({ cwd, agentDir, settingsManager,
      noExtensions: true, noPromptTemplates: true, noThemes: true, noContextFiles: true, noSkills: false });
    await resourceLoader.reload();
    const loaded = resourceLoader.getSkills();
    if (loaded.diagnostics.length || (discovery.mode === "baseline" ? loaded.skills.length !== 0 || skillsPath !== "-"
      : loaded.skills.length !== 1 || loaded.skills[0].name !== discovery.name ||
        loaded.skills[0].filePath !== expectedSkill || loaded.skills[0].disableModelInvocation || resolve(skillsPath) !== skillRoot)) discoveryUnavailable();
    summary.discovery = { mode: discovery.mode, discovered_paths: discovery.mode === "baseline" ? [] : [`/skill-eval-installed/skills/${discovery.name}/SKILL.md`],
      listed_paths: [], forced_context: false };
  } else {
    const loaded = skillsPath === "-" ? { skills: [], diagnostics: [] } : sdk.loadSkillsFromDir({ dir: skillsPath, source: "benchmark" });
    if (loaded.diagnostics.some((d) => d.type === "error") ||
        (skillsPath !== "-" && (loaded.skills.length !== 1 || loaded.skills[0].disableModelInvocation))) throw new Error("Expected one available injected skill");
    resourceLoader = {
      getExtensions: () => ({ extensions: [], errors: [], runtime: sdk.createExtensionRuntime() }),
      getSkills: () => loaded, getPrompts: () => ({ prompts: [], diagnostics: [] }),
      getThemes: () => ({ themes: [], diagnostics: [] }), getAgentsFiles: () => ({ agentsFiles: [] }),
      getSystemPrompt: () => undefined, getSystemPromptSource: () => undefined,
      getAppendSystemPrompt: () => [], getAppendSystemPromptSources: () => [],
      extendResources: () => {}, reload: async () => {}
    };
    skillRoot = skillsPath === "-" ? null : resolve(skillsPath);
  }
  ({ session } = await sdk.createAgentSession({ cwd, agentDir,
    modelRuntime: runtime, model, thinkingLevel: "low", resourceLoader, settingsManager,
    sessionManager: sdk.SessionManager.inMemory(cwd), tools: ["read", "bash", "edit", "write"] }));
  if (discovery && discovery.mode !== "baseline") {
    if (!session.systemPrompt.includes(`<location>${expectedSkill}</location>`)) discoveryUnavailable();
    summary.discovery.listed_paths = [...summary.discovery.discovered_paths];
  }
  const reads = new Map();
  session.subscribe((event) => {
    if (event.type === "tool_execution_start") {
      if (["read", "bash", "edit", "write"].includes(event.toolName))
        summary.tool_calls[event.toolName] = Math.min(1000, (summary.tool_calls[event.toolName] || 0) + 1);
      if (event.toolName === "read" && typeof event.args?.path === "string" && skillRoot &&
          (!discovery || discovery.mode !== "baseline") && reads.size < 64) {
        const path = resolve(cwd, event.args.path);
        if (path.startsWith(skillRoot + "/") && (!discovery || installedSkillFiles?.has(path))) {
          const safe = discovery ? "/skill-eval-installed/skills/" + discovery.name + path.slice(skillRoot.length) : path;
          if (safe.length <= 1000) reads.set(event.toolCallId, safe);
        }
      }
    }
    if (event.type === "tool_execution_end" && !event.isError && reads.has(event.toolCallId)) {
      const path = reads.get(event.toolCallId);
      reads.delete(event.toolCallId);
      if (summary.skill_files_read.length < 64 && !summary.skill_files_read.includes(path)) summary.skill_files_read.push(path);
    }
    if (event.type === "message_end" && event.message?.role === "assistant") {
      const usage = event.message.usage || {};
      summary.input_tokens += usage.input || 0;
      summary.output_tokens += usage.output || 0;
      summary.cache_tokens += (usage.cacheRead || 0) + (usage.cacheWrite || 0);
      summary.cost_usd += usage.cost?.total || 0;
    }
  });
  let instruction = await readFile(instructionPath, "utf8");
  if (discovery?.mode === "forced") {
    instruction = `DIAGNOSTIC: explicitly forced full-body skill context. Skill directory: ${skillRoot}\n\n${await readFile(expectedSkill, "utf8")}\n\nTask request:\n${instruction}`;
    summary.discovery.forced_context = true;
  }
  await session.prompt(instruction, { expandPromptTemplates: false });
  const last = [...session.messages].reverse().find((m) => m.role === "assistant");
  summary.stop_reason = last?.stopReason || "error";
  summary.ok = summary.stop_reason === "stop";
} catch {
  summary.ok = false;
  summary.stop_reason = "error";
} finally {
  session?.dispose();
  const summaryPath = process.argv[5];
  await writeFile(summaryPath, JSON.stringify(summary) + "\n", { mode: 0o644 });
  if (!summary.ok) process.exitCode = 1;
}
