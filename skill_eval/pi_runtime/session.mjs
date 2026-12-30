// A fresh Pi SDK session with only the trial's explicitly injected skills.
import { readFile, unlink, writeFile } from "node:fs/promises";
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
  const loaded = skillsPath === "-" ? { skills: [], diagnostics: [] } : sdk.loadSkillsFromDir({ dir: skillsPath, source: "benchmark" });
  if (loaded.diagnostics.some((d) => d.type === "error") ||
      (skillsPath !== "-" && (loaded.skills.length !== 1 || loaded.skills[0].disableModelInvocation))) throw new Error("Expected one available injected skill");
  const resourceLoader = {
    getExtensions: () => ({ extensions: [], errors: [], runtime: sdk.createExtensionRuntime() }),
    getSkills: () => loaded, getPrompts: () => ({ prompts: [], diagnostics: [] }),
    getThemes: () => ({ themes: [], diagnostics: [] }), getAgentsFiles: () => ({ agentsFiles: [] }),
    getSystemPrompt: () => undefined, getSystemPromptSource: () => undefined,
    getAppendSystemPrompt: () => [], getAppendSystemPromptSources: () => [],
    extendResources: () => {}, reload: async () => {}
  };
  const cwd = process.cwd();
  ({ session } = await sdk.createAgentSession({ cwd, agentDir: join(dirname(requestPath), "empty-agent"),
    modelRuntime: runtime, model, thinkingLevel: "low", resourceLoader,
    settingsManager: sdk.SettingsManager.inMemory({ compaction: { enabled: false }, retry: { enabled: false, maxRetries: 0 } }),
    sessionManager: sdk.SessionManager.inMemory(cwd), tools: ["read", "bash", "edit", "write"] }));
  const reads = new Map();
  session.subscribe((event) => {
    if (event.type === "tool_execution_start") {
      summary.tool_calls[event.toolName] = (summary.tool_calls[event.toolName] || 0) + 1;
      if (event.toolName === "read" && typeof event.args?.path === "string" && skillsPath !== "-") {
        const path = resolve(cwd, event.args.path);
        if (path.startsWith(resolve(skillsPath) + "/")) reads.set(event.toolCallId, path);
      }
    }
    if (event.type === "tool_execution_end" && !event.isError && reads.has(event.toolCallId)) {
      const path = reads.get(event.toolCallId);
      if (!summary.skill_files_read.includes(path)) summary.skill_files_read.push(path);
    }
    if (event.type === "message_end" && event.message?.role === "assistant") {
      const usage = event.message.usage || {};
      summary.input_tokens += usage.input || 0;
      summary.output_tokens += usage.output || 0;
      summary.cache_tokens += (usage.cacheRead || 0) + (usage.cacheWrite || 0);
      summary.cost_usd += usage.cost?.total || 0;
    }
  });
  await session.prompt(await readFile(instructionPath, "utf8"), { expandPromptTemplates: false });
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
