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
import path from "node:path";

export const MAX_FILES = 4;
export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 50 * 1024 * 1024;
const UUID = /^[0-9a-fA-F-]{36}$/;
const TYPE = /^[a-z0-9.+-]{1,60}\/[a-z0-9.+-]{1,80}$/;
export const PRIVATE_KEY = /-----BEGIN ((RSA|EC|DSA|OPENSSH|ENCRYPTED) )?PRIVATE KEY-----/;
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
    || /^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$/.test(base) || base.includes("keybox") || base.includes("bridge.token");
}

export function replyFilesPrompt(outbox) {
  return "\n\nGiving the person a file (Word, PDF, spreadsheet, audio, anything they should download): "
    + `save a copy directly in ${outbox}/ before you finish. Every file there is attached to your reply as a `
    + "download, up to 4 files of 25 MB each. The person may be on a phone and cannot reach this server, so "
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
  if (name === "." || name === ".." || name.includes("/") || /[\r\n]/.test(name) || name.length > 255) throw new Error("unsafe file name");
  if (looksLikeCredential(name)) throw new Error("looks like a credential");
  if (!folderSafe(outbox)) throw new Error("the reply folder is not safe");
  let fd;
  try { fd = openSync(path.join(outbox, name), constants.O_RDONLY | constants.O_NOFOLLOW); }
  catch (e) { throw new Error(e?.code === "ELOOP" ? "links are not sent" : "could not be opened"); }
  try {
    const info = fstatSync(fd);
    if (!info.isFile()) throw new Error("not a regular file");
    if (info.nlink > 1) throw new Error("hard links are not sent");
    if (!(info.size > 0 && info.size <= MAX_FILE_BYTES)) throw new Error("empty or larger than 25 MB");
    const data = Buffer.alloc(info.size);
    let off = 0;
    while (off < info.size) { const n = readSync(fd, data, off, info.size - off, off); if (!n) break; off += n; }
    if (off !== info.size) throw new Error("changed while being read");
    if (PRIVATE_KEY.test(data.subarray(0, 64 * 1024).toString("latin1"))) throw new Error("contains a private key");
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
  } catch { throw new Error("could not reach OpenBot"); }
  let answer = {};
  try { answer = await r.json(); } catch {}
  if (!r.ok) throw new Error(typeof answer?.error === "string" ? answer.error.slice(0, 200) : `OpenBot refused it (${r.status})`);
  if (!(typeof answer?.id === "string" && UUID.test(answer.id) && typeof answer?.mimeType === "string" && TYPE.test(answer.mimeType)))
    throw new Error("OpenBot gave an unexpected answer");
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
      if (total + data.length > MAX_TOTAL_BYTES) throw new Error("the reply's files would pass 50 MB");
      if (!(url && credential && assertion)) throw new Error("this conversation cannot receive files");
      const answer = await upload(url, credential, assertion, name, data, fetchImpl);
      total += data.length;
      log(`agent file sent name=${JSON.stringify(name)} bytes=${data.length} type=${answer.mimeType} id=${answer.id}`);
      links.push(`[${linkName(name)}](/api/attachments/${answer.id} "${answer.mimeType}")`);
    } catch (e) {
      notes.push(`${name}: ${e.message}`);
      log(`agent file refused name=${JSON.stringify(name)} reason=${e.message}`);
    }
  }
  const parts = reply.trim() ? [reply.trimEnd()] : [];
  if (notes.length) parts.push("Not attached:\n" + notes.map((n) => `- ${n}`).join("\n"));
  if (links.length) parts.push(links.join("\n"));
  return parts.join("\n\n");
}
