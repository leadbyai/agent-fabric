// Files a Claude SDK agent hands back to the person, through OpenBot's file route.
// The JS twin of the gateways' agent_files.py: same limits, same refusals, same link lines.
//
// Each run that carries a signed run (forwardedProps.openbotRun) gets a private per-reply folder inside
// its conversation workspace. Every regular file the agent leaves there is sent to OpenBot's
// /api/agent-fabric/attachments with the credential OpenBot presented and the signed run; the reply
// gets one link line per file:  [report.pdf](/api/attachments/<uuid> "application/pdf")
//
// Refused before anything is sent: links (O_NOFOLLOW), hard links, anything that is not a regular file,
// credential-like names, files holding a private-key PEM header, more than 4 files, more than 25 MB per
// file or 50 MB per reply. Paths named in the reply text are never read; only the per-reply folder is.
import { closeSync, constants, fstatSync, lstatSync, openSync, readSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";

/** A reason in the bridge's own words. `short`: its short form. */
export class Ours extends Error {
  constructor(text, short = text) { super(text); this.short = short; }
}
const typeOf = (v) => (typeof v === "string" && /^(?:[A-Z][A-Za-z]{1,30})?(?:Error|Exception)$/.test(v) ? v : null);
const codeOf = (v) => (typeof v === "string" && (Object.hasOwn(os.constants.errno, v) || /^(?:ENOTFOUND|EAI_[A-Z]{2,12}|(?:UND_)?ERR_[A-Z0-9_]{2,60})$/.test(v)) ? v : null);
export const errorType = (e) => typeOf(e?.name) ?? "Error";
/** Any other error in one fixed form: type, code, length of its text, and the place in the bridge's own files. */
export function errorKind(e) {
  const at = /\/((?:claude_sdk_bridge|inbound_files|agent_files|kept_files)\.mjs:\d+):\d+/.exec(String(e?.stack ?? ""))?.[1];
  return [errorType(e), codeOf(e?.code), `${String(e?.message ?? "").length} characters`, at].filter(Boolean).join(", ");
}
export const shortReason = (e) => (e instanceof Ours ? e.short : errorKind(e));

export const MAX_FILES = 4;
export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 50 * 1024 * 1024;
const UUID = /^[0-9a-fA-F-]{36}$/;
const TYPE = /^[a-z0-9.+-]{1,60}\/[a-z0-9.+-]{1,80}$/;
export const PRIVATE_KEY = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----|PuTTY-User-Key-File-/;
const CLAIMS = {
  ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/mp4", ".wav": "audio/wav",
  ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".weba": "audio/webm",
  ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
  ".pdf": "application/pdf", ".zip": "application/zip", ".csv": "text/csv", ".md": "text/markdown",
  ".txt": "text/plain", ".json": "application/json",
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
};

/** OpenBot's file route: https, or http to a loopback/private/CGNAT address; no credentials or query. */
export function filesUrlOk(value) {
  let u;
  try { u = new URL(value); } catch { return false; }
  if (u.username || u.password || u.search || u.hash || !u.hostname) return false;
  if (!u.pathname.endsWith("/api/agent-fabric/attachments")) return false;
  if (u.protocol === "https:") return true;
  if (u.protocol !== "http:") return false;
  const h = u.hostname;
  const m = /^(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(h);
  if (!m) return h === "localhost";
  const [a, b] = [Number(m[1]), Number(m[2])];
  return a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 100 && b >= 64 && b <= 127);
}

export function looksLikeCredential(name) {
  const base = name.toLowerCase().replaceAll("\\", "/").split("/").pop();
  return base.startsWith(".env") || ["auth.json", "credentials.json", ".netrc", ".pgpass"].includes(base)
    || [".pem", ".key", ".p12", ".pfx"].some((s) => base.endsWith(s))
    || /^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$/.test(base) || base.includes("keybox") || base.includes("bridge.token")
    // Cloud and service credentials by their usual names: AWS `credentials`, kube `config`, token files,
    // OAuth client secrets, PuTTY keys.
    || ["credentials", "config", "token.json", "kubeconfig"].includes(base)
    || [".token", ".ppk"].some((s) => base.endsWith(s)) || /^client_secret.*\.json$/.test(base);
}

export function replyFilesPrompt(outbox, { sendFile = false } = {}) {
  // The limits depend on the server: OpenBot 1.2+ (send_file) takes 4 pictures and 4 other files, 25 MB each
  // and 32 MB per reply (the LeadByAI companion keeps what 1.3.x refuses); 1.0.x takes 4 files of 25 MB each.
  const limits = sendFile ? "up to 4 pictures and 4 other files, 25 MB each and 32 MB in all" : "up to 4 files of 25 MB each";
  return "\n\nGiving the person a file (Word, PDF, spreadsheet, audio, pictures and screenshots too, anything they "
    + `should see or download): save a copy directly in ${outbox}/ before you finish. Every file there is attached `
    + `to your reply, ${limits}. The person may be on a phone and cannot reach this server, so `
    + "never answer with a server path instead.";
}

/** The reply folder and its parent must be real directories, never symbolic links (checked before every read). */
export function folderSafe(outbox) {
  try {
    const box = lstatSync(outbox), parent = lstatSync(path.dirname(outbox));
    return box.isDirectory() && !box.isSymbolicLink() && parent.isDirectory() && !parent.isSymbolicLink();
  } catch { return false; }
}

function deliverableNames(outbox) {
  return readdirSync(outbox).sort().filter((n) => !n.startsWith(".") && !n.endsWith(".tmp"));
}

export function readSafely(outbox, name) {
  if (name === "." || name === ".." || name.includes("/") || /[\r\n]/.test(name) || name.length > 255) throw new Ours("unsafe file name");
  if (looksLikeCredential(name)) throw new Ours("looks like a credential");
  if (!folderSafe(outbox)) throw new Ours("the reply folder is not safe");
  let fd;
  try { fd = openSync(path.join(outbox, name), constants.O_RDONLY | constants.O_NOFOLLOW); }
  catch (e) { throw new Ours(e?.code === "ELOOP" ? "links are not sent" : "could not be opened"); }
  try {
    const info = fstatSync(fd);
    if (!info.isFile()) throw new Ours("not a regular file");
    if (info.nlink > 1) throw new Ours("hard links are not sent");
    if (!(info.size > 0 && info.size <= MAX_FILE_BYTES)) throw new Ours("empty or larger than 25 MB");
    const data = Buffer.alloc(info.size);
    let off = 0;
    while (off < info.size) { const n = readSync(fd, data, off, info.size - off, off); if (!n) break; off += n; }
    if (off !== info.size) throw new Ours("changed while being read");
    if (PRIVATE_KEY.test(data.toString("latin1"))) throw new Ours("contains a private key");
    return data;
  } finally { closeSync(fd); }
}

export async function upload(url, credential, assertion, name, data, fetchImpl = fetch) {
  const ext = path.extname(name).toLowerCase();
  let r;
  try {
    r = await fetchImpl(url, { method: "POST", signal: AbortSignal.timeout(120000),
      headers: { "content-type": "application/json", "x-agent-fabric-credential": credential, "user-agent": "agent-fabric-claude-sdk" },
      body: JSON.stringify({ run: assertion, name, mimeType: CLAIMS[ext] ?? "application/octet-stream", data: data.toString("base64") }) });
  } catch { throw new Ours("could not reach OpenBot"); }
  let answer = {};
  try { answer = await r.json(); } catch {}
  // The short form: OpenBot's status and the length of its answer.
  if (!r.ok && typeof answer?.error === "string") throw new Ours(answer.error.slice(0, 200), `OpenBot refused it (${r.status}, ${answer.error.length} characters)`);
  if (!r.ok) throw new Ours(`OpenBot refused it (${r.status})`);
  if (!(typeof answer?.id === "string" && UUID.test(answer.id) && typeof answer?.mimeType === "string" && TYPE.test(answer.mimeType)))
    throw new Ours("OpenBot gave an unexpected answer");
  return answer;
}

const linkName = (n) => (n.replace(/[\[\]\r\n"]/g, "_").trim() || "file").slice(0, 160);

/** The reply with one link line per delivered file, and a plain note for any that was not. */
export async function deliverFiles(reply, outbox, { url, credential, assertion, log = () => {}, fetchImpl = fetch }) {
  if (!folderSafe(outbox)) {
    log("agent files refused: reply folder or its parent is not a plain directory");
    return (reply.trim() ? reply.trimEnd() + "\n\n" : "") + "Not attached: the reply folder is not safe.";
  }
  let names;
  try { names = deliverableNames(outbox); } catch { return reply; }
  if (!names.length) return reply;
  const links = [], notes = [];
  let total = 0;
  for (const name of names) {
    if (links.length >= MAX_FILES) { notes.push(`${name}: a reply can carry at most ${MAX_FILES} files`); continue; }
    try {
      const data = readSafely(outbox, name);
      if (total + data.length > MAX_TOTAL_BYTES) throw new Ours("the reply's files would pass 50 MB");
      if (!(url && credential && assertion)) throw new Ours("this conversation cannot receive files");
      const answer = await upload(url, credential, assertion, name, data, fetchImpl);
      total += data.length;
      log(`agent file sent bytes=${data.length} type=${answer.mimeType} id=${answer.id}`);
      links.push(`[${linkName(name)}](/api/attachments/${answer.id} "${answer.mimeType}")`);
    } catch (e) {
      notes.push(`${name}: ${e.message}`);
      log(`agent file refused reason=${shortReason(e)}`);
    }
  }
  const parts = reply.trim() ? [reply.trimEnd()] : [];
  if (notes.length) parts.push("Not attached:\n" + notes.map((n) => `- ${n}`).join("\n"));
  if (links.length) parts.push(links.join("\n"));
  return parts.join("\n\n");
}

// ---------------------------------------------------------------------------------------------------
// OpenBot 1.2+: files go back through OpenBot's own `send_file` tool, not the file route above.
// A server that offers it lists `send_file` in the run's `tools`. Each file in the reply folder is then
// handed back as an AG-UI tool call before RUN_FINISHED; OpenBot runs the tool (it checks the bytes as
// an upload and stores the file in the conversation) and starts a CONTINUATION RUN, under the same runId,
// carrying the results. That run is answered by the bridge and never reaches the agent.
// Observed on OpenBot 1.2.14 (fixtures in tests): every later turn carries each send_file call's
// arguments (the file's base64), so bodies grow with every file sent (MAX_BODY in the bridge).
// Without `send_file` in the tools (OpenBot 1.0.x) the file route above is used unchanged.
// ---------------------------------------------------------------------------------------------------
export const SEND_FILE = "send_file";
// One reply: up to 4 pictures and 4 other files, 25 MB each, 32 MB in all. OpenBot 1.3.x keeps only 8 MB and refuses
// zip, audio and video; the LeadByAI companion in front of it keeps those and the reply carries a link instead.
export const SEND_FILE_MAX_IMAGES = 4;
export const SEND_FILE_MAX_OTHER = 4;
export const SEND_FILE_MAX_BYTES = 25 * 1024 * 1024;
export const SEND_FILE_MAX_TOTAL = 32 * 1024 * 1024;
const IMAGE_SUFFIXES = [".png", ".jpg", ".jpeg", ".webp"];
const isImage = (name) => IMAGE_SUFFIXES.some((s) => name.toLowerCase().endsWith(s));

/** True when this run's server offers its `send_file` tool. */
export function offersSendFile(body) {
  return Array.isArray(body?.tools) && body.tools.some((t) => t && t.name === SEND_FILE);
}

const toolCalls = (m) => (Array.isArray(m?.toolCalls) ? m.toolCalls : Array.isArray(m?.tool_calls) ? m.tool_calls : [])
  .filter((c) => c && typeof c === "object");
const callName = (call) => (typeof call?.function?.name === "string" ? call.function.name
  : typeof call?.name === "string" ? call.name : null);
function callFileName(call) {
  const args = call?.function?.arguments ?? call?.arguments;
  try {
    const parsed = typeof args === "string" ? JSON.parse(args) : args;
    return typeof parsed?.name === "string" ? parsed.name : null;
  } catch { return null; }
}

/** The send_file results when this run is OpenBot's continuation after our calls, else null.
 *  FAIL CLOSED: any `tool` result for a send_file call after the latest person's message makes the run a
 *  continuation, wherever it sits (a trailing system note, another tool's call, `tool_calls` spelling). A
 *  real turn always ends with the person's new message, after any result. */
export function sendFileContinuation(body) {
  const messages = Array.isArray(body?.messages) ? body.messages : null;
  if (!messages?.length) return null;
  let latestUser = -1;
  messages.forEach((m, i) => { if (m?.role === "user") latestUser = i; });
  const tail = messages.slice(latestUser + 1).filter((m) => m && typeof m === "object");
  const calls = new Map();
  for (const m of tail) if (m.role === "assistant") for (const c of toolCalls(m))
    if (callName(c) === SEND_FILE && typeof c.id === "string") calls.set(c.id, c);
  const results = [];
  for (const m of tail) {
    const id = m.toolCallId ?? m.tool_call_id;
    if (m.role !== "tool" || !calls.has(id)) continue;
    let parsed = null;
    try { parsed = typeof m.content === "string" ? JSON.parse(m.content) : m.content; } catch { parsed = null; }
    const result = parsed && typeof parsed === "object" ? { ...parsed } : { ok: false, error: "unreadable result" };
    if (result.name === undefined) result.name = callFileName(calls.get(id));
    results.push(result);
  }
  return results.length ? results : null;
}

/** Nothing when every file arrived (OpenBot draws each file's card); otherwise which didn't and why. */
export function continuationText(results) {
  const notes = results.filter((r) => r.ok !== true).map((r) =>
    `- ${r.file?.name ?? r.name ?? "a file"}: ${String(r.error ?? r.message ?? "OpenBot refused it").slice(0, 200)}`);
  return notes.length ? "Not attached:\n" + notes.join("\n") : "";
}

/** Stored with a send_file reply: a replayed run carries the text only, so it says which files went with it. */
export function replayNote(names) {
  return names.length ? `\n\n(Files sent with this reply: ${names.join(", ")}. If they aren't shown above, ask for them again.)` : "";
}

/** Files to hand back with `send_file`, read with the file route's rules, and the reply with a note for any
 *  file refused here. Pictures and other files have their own limits (other files first), so screenshots
 *  never crowd out a document. A folder that can't be listed is said in the reply. */
export function collectForSendFile(reply, outbox, { log = () => {} } = {}) {
  const withNote = (text) => (reply.trim() ? reply.trimEnd() + "\n\n" : "") + text;
  if (!folderSafe(outbox)) {
    log("agent files refused: reply folder or its parent is not a plain directory");
    return { reply: withNote("Not attached: the reply folder is not safe."), files: [] };
  }
  let names;
  try { names = deliverableNames(outbox); } catch (e) {
    log(`agent files refused: reply folder unreadable (${errorKind(e)})`);
    return { reply: withNote("Not attached: the files could not be read."), files: [] };
  }
  names.sort((a, b) => Number(isImage(a)) - Number(isImage(b)));
  const files = [], notes = [];
  let total = 0, images = 0, other = 0;
  for (const name of names) {
    const image = isImage(name);
    if (image && images >= SEND_FILE_MAX_IMAGES) { notes.push(`${name}: a reply can carry at most ${SEND_FILE_MAX_IMAGES} pictures`); continue; }
    if (!image && other >= SEND_FILE_MAX_OTHER) { notes.push(`${name}: a reply can carry at most ${SEND_FILE_MAX_OTHER} files besides pictures`); continue; }
    try {
      const data = readSafely(outbox, name);
      if (data.length > SEND_FILE_MAX_BYTES) throw new Ours("larger than 25 MB");
      if (total + data.length > SEND_FILE_MAX_TOTAL) throw new Ours("the reply's files would pass 32 MB");
      total += data.length; if (image) images += 1; else other += 1;
      files.push({ name, data });
      log(`agent file to send_file bytes=${data.length}`);
    } catch (e) {
      notes.push(`${name}: ${e.message}`);
      log(`agent file refused reason=${shortReason(e)}`);
    }
  }
  if (notes.length) reply = withNote("Not attached:\n" + notes.map((n) => `- ${n}`).join("\n"));
  return { reply, files };
}

/** One AG-UI tool call per file, for OpenBot's `send_file`. */
export function sendFileEvents(files, newId) {
  const parent = newId(), events = [];
  for (const f of files) {
    const call = "call_" + newId().replace(/-/g, "").slice(0, 24);
    events.push({ type: "TOOL_CALL_START", toolCallId: call, toolCallName: SEND_FILE, parentMessageId: parent });
    events.push({ type: "TOOL_CALL_ARGS", toolCallId: call,
      delta: JSON.stringify({ name: f.name, content: Buffer.from(f.data).toString("base64"), encoding: "base64" }) });
    events.push({ type: "TOOL_CALL_END", toolCallId: call });
  }
  return events;
}
