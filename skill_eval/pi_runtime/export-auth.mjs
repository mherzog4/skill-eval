// Resolve one provider through Pi's API. Never print credentials or copy its store.
import { writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

let runtime;
try {
  const [sdkPath, modelRef, destination] = process.argv.slice(2);
  const [provider, ...parts] = modelRef.split("/");
  if (provider !== "openai-codex" || !parts.join("/")) throw new Error("Unsupported provider");
  const { ModelRuntime } = await import(pathToFileURL(sdkPath).href);
  runtime = await ModelRuntime.create({ modelsPath: null, refreshOnCreate: false, allowModelNetwork: false });
  const model = runtime.getModel(provider, parts.join("/"));
  if (!model) throw new Error("Model unavailable");
  const resolved = await runtime.getAuth(model, { minOAuthValidityMs: 30 * 60 * 1000, signal: AbortSignal.timeout(20000) });
  const auth = resolved?.auth;
  if (!auth || typeof auth.apiKey !== "string" || !auth.apiKey) throw new Error("Auth unavailable");
  const selected = { apiKey: auth.apiKey };
  if (auth.headers) selected.headers = auth.headers;
  if (auth.baseUrl) {
    const url = new URL(auth.baseUrl);
    if (url.protocol !== "https:" || url.hostname !== "chatgpt.com" || url.username || url.password) throw new Error("Unexpected endpoint");
    selected.baseUrl = auth.baseUrl;
  }
  const claims = JSON.parse(Buffer.from(auth.apiKey.split(".")[1], "base64url").toString("utf8"));
  const expires = Math.min(claims.exp * 1000, Date.now() + 15 * 60 * 1000);
  if (!Number.isFinite(expires) || expires < Date.now() + 5 * 60 * 1000) throw new Error("Access expires too soon");
  await writeFile(destination, JSON.stringify({ model: modelRef, auth: selected, expires }), { mode: 0o600, flag: "wx" });
  console.log("Scoped Pi authentication is ready.");
} catch {
  console.error("Pi could not resolve the configured model and OAuth access. No model call was made.");
  process.exitCode = 1;
} finally {
  if (runtime) {
    try { await runtime.settleCredentialWrites(); } catch { process.exitCode = 1; }
  }
}
