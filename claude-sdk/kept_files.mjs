// Files the companion keeps for a person (OpenBot 1.3.x; the Python twin is kept_files.py).
//
// OpenBot 1.3.x refuses a zip, audio or video file at any size, and anything over 8 MB. In front of it, the
// LeadByAI companion keeps such a file and the person's message carries a link to it:
//   [plans.zip (12.0 MB)](/api/lbai/bigfiles/<uuid>/plans.zip)
// Before the agent gets the turn, the bridge asks the companion for each linked file through its file route,
// with the run OpenBot signed for this turn and the credential OpenBot presented on this request:
//   POST <files route> {"run": <signed run>, "attachmentId": <uuid>}   x-agent-fabric-credential: <credential>
// The companion answers only when the run's own conversation is the file's conversation, so a link from
// another chat gets a 404 and nothing. The file is then saved like any attachment.
// The route: SDK_BRIDGE_KEPT_FILES_URL (…/api/agent-fabric/files), or next to SDK_BRIDGE_FILES_URL
// (…/api/agent-fabric/attachments). Off when neither is set, and for anything but OpenBot's own signed runs.

import { isIP } from "node:net";
import { PRIVATE_KEY, looksLikeCredential } from "./agent_files.mjs";

export const MAX_KEPT_FILES = 4;
export const MAX_KEPT_LINKS = 20;   // links read from one message; any beyond MAX_KEPT_FILES (or the room) get a note
export const MAX_KEPT_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_KEPT_TOTAL_BYTES = 32 * 1024 * 1024;
const LINK = /\/api\/lbai\/bigfiles\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/([^\s)"'<>\]]{1,4096})/g;
const TYPE = /^[a-z0-9.+-]{1,60}\/[a-z0-9.+-]{1,80}$/;

const SAVED_NAME_MAX = 96;   // safeFilename keeps at most 96 characters of a saved file's name

/** A file name fit for the prompt: the last path part, no line breaks or other control or markup characters. */
export function safeName(raw) {
  const last = String(raw ?? "").replace(/\\/g, "/").split("/").pop();
  // Letters and digits of any script, "_", ".", " ", "-"; nothing else (no line breaks, no markup).
  let name = last.replace(/[^\p{L}\p{N}_. -]+/gu, "_").replace(/^[ .]+|[ .]+$/g, "");
  if (name.length > SAVED_NAME_MAX) {
    // Keep the last extension (up to 12 characters), as the companion's cleanName does. 96, not more: the bridge
    // saves the file under safeFilename (inbound_files.mjs), which cuts at 96 and would drop the extension again.
    const dot = name.lastIndexOf(".");
    const ext = dot > 0 && name.length - dot <= 12 ? name.slice(dot) : "";
    name = name.slice(0, SAVED_NAME_MAX - ext.length).replace(/[ .]+$/, "") + ext;
  }
  return name || "file";
}

/** The kept-file links in the person's text: [{id, name}], each id once, at most MAX_KEPT_LINKS. */
export function keptLinks(text) {
  const out = [], seen = new Set();
  for (const m of String(text ?? "").matchAll(LINK)) {
    if (seen.has(m[1])) continue;
    seen.add(m[1]);
    let name;
    try { name = decodeURIComponent(m[2]); } catch { name = "file"; }
    out.push({ id: m[1], name: safeName(name) });
    if (out.length >= MAX_KEPT_LINKS) break;
  }
  return out;
}

function routeOk(value) {
  let u;
  try { u = new URL(value); } catch { return false; }
  if (u.username || u.password || u.search || u.hash || !u.hostname) return false;
  if (!u.pathname.endsWith("/api/agent-fabric/files")) return false;
  if (u.protocol === "https:") return true;
  if (u.protocol !== "http:") return false;
  const h = u.hostname.replace(/^\[|\]$/g, "");
  if (isIP(h) === 6) return h === "::1";
  if (isIP(h) === 4) {
    const [a, b] = h.split(".").map(Number);
    return a === 127 || a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 100 && b >= 64 && b <= 127);
  }
  return !h.includes(".");   // a service name inside the deployment's own network (no dots), never a public name
}

/** SDK_BRIDGE_KEPT_FILES_URL, else the file route next to the attachments route. */
export function keptFilesRoute(env, attachmentsUrl) {
  const explicit = (env?.SDK_BRIDGE_KEPT_FILES_URL || "").trim();
  if (explicit) return routeOk(explicit) ? explicit : null;
  if (!attachmentsUrl) return null;
  try {
    const u = new URL(attachmentsUrl);
    if (!u.pathname.endsWith("/attachments")) return null;
    u.pathname = u.pathname.slice(0, -"/attachments".length) + "/files";
    u.search = ""; u.hash = "";
    return routeOk(u.toString()) ? u.toString() : null;
  } catch { return null; }
}

/** One kept file: {mime, data}; throws with a short reason. */
export async function fetchKept(url, credential, assertion, id, fetchImpl = fetch) {
  let r;
  try {
    r = await fetchImpl(url, { method: "POST", signal: AbortSignal.timeout(60_000),
      headers: { "content-type": "application/json", "x-agent-fabric-credential": credential, "user-agent": "agent-fabric-kept-files/1.0" },
      body: JSON.stringify({ run: assertion, attachmentId: id }), redirect: "manual" });
  } catch { throw new Error("could not reach the file store"); }
  // A redirect is refused, never followed: the credential must not go to another address.
  if (r.type === "opaqueredirect" || (r.status >= 300 && r.status < 400)) {
    await r.body?.cancel?.().catch?.(() => {});
    throw new Error("the file store redirected; refused");
  }
  if (!r.ok) {
    await r.body?.cancel?.().catch?.(() => {});
    throw new Error(r.status === 404 ? "not in this conversation" : `refused (${r.status})`);
  }
  const length = Number(r.headers.get("content-length") ?? "NaN");
  if (Number.isFinite(length) && length > MAX_KEPT_FILE_BYTES) { await r.body?.cancel?.().catch?.(() => {}); throw new Error("over 25 MB"); }
  const data = Buffer.from(await r.arrayBuffer());
  if (data.length > MAX_KEPT_FILE_BYTES) throw new Error("over 25 MB");
  const mime = (r.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  return { mime: TYPE.test(mime) ? mime : "application/octet-stream", data };
}

/** The linked kept files as inbound files [{name, mime, data}], and refusals [{name, reason, code}]. */
// `used`: the bytes the person attached already, so the turn's files stay within MAX_KEPT_TOTAL_BYTES together.
// A linked file is refused like an attached one when it is named like a credential or holds a private key.
export async function fetchLinked(text, forwardedProps, credential, route, { room = MAX_KEPT_FILES, used = 0, fetchImpl = fetch, log = () => {} } = {}) {
  const found = keptLinks(text);
  const assertion = forwardedProps?.openbotRun;
  if (!found.length || !route || typeof assertion !== "string" || !assertion || assertion.length > 4096
      || typeof credential !== "string" || !credential || credential.length > 4096) return { files: [], refused: [] };
  const files = [], refused = [];
  let total = Math.max(0, used);
  const take = Math.max(0, Math.min(room, MAX_KEPT_FILES));
  for (const { name } of found.slice(take))
    refused.push({ name, reason: `the linked file wasn't opened: one message brings at most ${MAX_KEPT_FILES} files`, code: "kept_too_many" });
  for (const { id, name } of found.slice(0, take)) {
    if (looksLikeCredential(name)) {
      refused.push({ name, reason: "it looks like a credential", code: "credential" });
      continue;
    }
    try {
      const { mime, data } = await fetchKept(route, credential, assertion, id, fetchImpl);
      if (PRIVATE_KEY.test(data.toString("latin1"))) {
        refused.push({ name, reason: "it contains a private key", code: "private_key" });
        log("kept file refused reason=private_key");
        continue;
      }
      if (total + data.length > MAX_KEPT_TOTAL_BYTES) throw new Error("the turn's files would pass 32 MB");
      total += data.length;
      files.push({ name, mime, data });
      log(`kept file fetched bytes=${data.length} type=${mime}`);
    } catch (e) {
      refused.push({ name, reason: `the linked file couldn't be had: ${e.message}`, code: "kept_unavailable" });
      log(`kept file not fetched reason=${String(e.message).slice(0, 60)}`);
    }
  }
  return { files, refused };
}
