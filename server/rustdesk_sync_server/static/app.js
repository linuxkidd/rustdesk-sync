"use strict";
const $ = (s, root = document) => root.querySelector(s);
const b64u = buf => btoa(String.fromCharCode(...new Uint8Array(buf)))
  .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = s => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));

async function call(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.message || `Server error (${r.status})`), { code: data.error });
  return data;
}

// ---- passkeys ----------------------------------------------------------
async function createPasskey(begin, finish, extra) {
  const { challenge_id, options: o } = await call(begin, extra);
  o.challenge = unb64u(o.challenge);
  o.user.id = unb64u(o.user.id);
  for (const c of o.excludeCredentials || []) c.id = unb64u(c.id);
  const c = await navigator.credentials.create({ publicKey: o });
  await call(finish, { ...extra, challenge_id, credential: {
    id: c.id, rawId: b64u(c.rawId), type: c.type, response: {
      clientDataJSON: b64u(c.response.clientDataJSON),
      attestationObject: b64u(c.response.attestationObject) } } });
}

async function signIn() {
  const { challenge_id, options: o } = await call("/auth/login/begin", {});
  o.challenge = unb64u(o.challenge);
  const c = await navigator.credentials.get({ publicKey: o });
  const r = c.response;
  await call("/auth/login/finish", { challenge_id, credential: {
    id: c.id, rawId: b64u(c.rawId), type: c.type, response: {
      clientDataJSON: b64u(r.clientDataJSON), authenticatorData: b64u(r.authenticatorData),
      signature: b64u(r.signature), userHandle: r.userHandle ? b64u(r.userHandle) : null } } });
}

// Run an action; if the server wants a fresh passkey check, do it and retry.
async function sensitive(fn) {
  try { return await fn(); } catch (e) {
    if (e.code !== "reauth") throw e;
    await signIn();
    return fn();
  }
}

function showError(e) {
  if (e && e.code === "signed_out") return gate();
  const text = !e ? "" : e.name === "NotAllowedError" ? "The passkey request was cancelled or timed out."
    : e.name === "InvalidStateError" ? "That device already has a passkey for this server." : e.message;
  for (const p of document.querySelectorAll(".error")) p.textContent = text;
}

function onClick(el, fn) {
  el.addEventListener("click", async () => {
    showError(null);
    el.disabled = true;
    try { await fn(); } catch (e) { showError(e); } finally { el.disabled = false; }
  });
}

// ---- rendering (textContent only, never HTML) ---------------------------
function row(cells) {
  const tr = document.createElement("tr");
  for (const c of cells) {
    const td = document.createElement("td");
    if (Array.isArray(c)) { td.className = "buttons"; td.append(...c); }
    else if (c && c.text !== undefined) { td.textContent = c.text; td.className = c.cls || ""; td.title = c.title || "";
      if (c.label) td.dataset.label = c.label; }
    else td.textContent = c;
    tr.append(td);
  }
  return tr;
}
function button(text, fn, cls = "") {
  const b = document.createElement("button");
  b.textContent = text; b.className = cls;
  onClick(b, fn);
  return b;
}
const full = t => new Date(t * 1000).toLocaleString();
function ago(t, now) {
  if (!t) return { text: "Never" };
  const s = Math.max(0, now - t);
  const text = s < 90 ? "Just now" : s < 5400 ? `${Math.round(s / 60)} min ago`
    : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
  return { text, title: full(t) };
}
function status(m, now) {
  if (m.revoked) return { text: "Revoked", cls: "muted", title: full(m.revoked) };
  if (m.expires && m.expires < now) return { text: "Token expired", cls: "bad" };
  if (m.enrolled) return { text: "Approved", cls: "good" };
  return { text: m.connected ? "Waiting for approval" : "Token not used yet", cls: "muted" };
}

function render(s) {
  const live = s.machines.filter(m => !m.revoked);
  const approved = live.filter(m => m.enrolled).length;
  const notices = [];
  if (s.rotate) notices.push("A key was revoked. The next approved PC to sync will change the sync key.");
  if (live.some(m => m.connected && !m.enrolled) && s.epoch) notices.push(
    "A PC is waiting for approval. Run “rustdesk-sync approve” on an approved PC and enter the code the new one shows.");
  if (approved && !s.recovery) notices.push(
    "There is no recovery key. Run “rustdesk-sync recovery-key” on an approved PC, or losing every PC means losing the synced data.");
  if (s.passkeys.length < 2) notices.push("Add a second passkey, so losing one device doesn't lock you out.");
  $("#notices").replaceChildren(...notices.map(t => {
    const d = document.createElement("div"); d.className = "notice"; d.textContent = t; return d; }));
  $("#summary").textContent = `${approved} approved, ${s.records} encrypted ${s.records === 1 ? "record" : "records"}. ` +
    "The server can't read them, so peer names aren't shown here.";

  $("#machines").replaceChildren(...s.machines.map(m => row([
    { text: m.name, cls: "name-cell" }, status(m, s.now),
    { ...ago(m.last_used, s.now), label: "Last used", ...(m.last_ip && { title: `${full(m.last_used)} from ${m.last_ip}` }) },
    m.revoked ? "" : { label: "Expires", text: m.expires ? new Date(m.expires * 1000).toLocaleDateString() : "Never" },
    m.revoked ? [button("Remove from list", () => act(`/dash/machines/${m.id}/forget`))]
      : [button("New token", () => replaceToken(m)), button("Revoke", () => revoke(m), "danger")] ])));
  if (!s.machines.length) $("#machines").append(row([{ text: "No machines yet. Create a token for your first PC.", cls: "muted" }]));

  $("#passkeys").replaceChildren(...s.passkeys.map(p => row([
    { text: p.name + (p.id === s.this_passkey ? " (this session)" : ""), cls: "name-cell" },
    { label: "Added", text: new Date(p.created * 1000).toLocaleDateString() },
    { ...ago(p.last_used, s.now), label: "Last used" },
    s.passkeys.length > 1 ? [button("Remove", () => removePasskey(p), "danger")] : "" ])));
  $("#audit").replaceChildren(...s.audit.map(a => row([
    full(a.at), { text: a.actor, cls: "name-cell" }, a.detail ? `${a.event}: ${a.detail}` : a.event, a.ip || "" ])));
}

// ---- dialogs and actions -------------------------------------------------
function ask({ title, body = "", name, expiry, ok, danger }) {
  const d = $("#form-dialog"), f = $("form", d);
  f.reset();
  $("h2", d).textContent = title;
  $(".body", d).textContent = body;
  $(".name", d).hidden = name === undefined;
  f.elements.name.required = name !== undefined;
  f.elements.name.placeholder = name || "";
  $(".expiry", d).hidden = !expiry;
  $(".ok", d).textContent = ok;
  $(".ok", d).className = danger ? "ok danger" : "ok primary";
  $(".cancel", d).onclick = () => d.close("");
  d.returnValue = "";
  d.showModal();
  return new Promise(res => d.addEventListener("close", () => res(d.returnValue === "ok"
    ? { name: f.elements.name.value, expires_days: Number(f.elements.expires.value) || null } : null), { once: true }));
}
function showToken(name, token) {
  $("#token-name").textContent = name;
  $("#token").textContent = token;
  $("#command").textContent = `rustdesk-sync connect ${location.origin}`;
  $("#copy").textContent = "Copy token";
  $("#token-dialog").showModal();
}
async function act(path, body = {}) { await call(path, body); await refresh(); }

async function newMachine() {
  const a = await ask({ title: "New machine token", name: "e.g. office-desktop", expiry: true, ok: "Create token" });
  if (!a) return;
  const { token } = await sensitive(() => call("/dash/machines", a));
  await refresh();
  showToken(a.name, token);
}
async function replaceToken(m) {
  const a = await ask({ title: `New token for ${m.name}?`, expiry: true, ok: "Replace token",
    body: "The current token stops working at once. The PC stays approved." });
  if (!a) return;
  const { token } = await sensitive(() => call(`/dash/machines/${m.id}/token`, { expires_days: a.expires_days }));
  await refresh();
  showToken(m.name, token);
}
async function revoke(m) {
  if (await ask({ title: `Revoke ${m.name}?`, ok: "Revoke", danger: true,
    body: "It stops syncing at once and your other PCs change the sync key. It keeps the logins it already has: " +
      "if it was lost or stolen, also change the RustDesk passwords on the machines it could reach." }))
    await act(`/dash/machines/${m.id}/revoke`);
}
async function removePasskey(p) {
  if (!await ask({ title: `Remove passkey ${p.name}?`, ok: "Remove", danger: true,
    body: "It can no longer sign in, and any session it started ends." })) return;
  await sensitive(() => call(`/dash/passkeys/${p.id}/delete`, {}));
  await refresh();
}
async function addPasskey() {
  const a = await ask({ title: "Add passkey", name: "e.g. Phone", ok: "Continue" });
  if (!a) return;
  await sensitive(() => createPasskey("/auth/passkey/begin", "/auth/passkey/finish", { name: a.name }));
  await refresh();
}

// ---- start ----------------------------------------------------------------
function gate() {
  const setup = location.pathname === "/setup" && location.hash.length > 1;
  $("#dash").hidden = true;
  $("#gate").hidden = false;
  $("#setup-form").hidden = !setup;
  $("#sign-in").hidden = setup;
  if (setup) $("#gate-text").textContent = "Create a passkey. It becomes your way to sign in here.";
}
async function refresh() {
  render(await call("/dash/state"));
  $("#gate").hidden = true;
  $("#dash").hidden = false;
}

$("#setup-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  showError(null);
  try {
    await createPasskey("/auth/setup/begin", "/auth/setup/finish",
      { code: location.hash.slice(1), name: ev.target.elements.name.value });
    history.replaceState(null, "", "/");
    await refresh();
  } catch (e) { showError(e); }
});
onClick($("#sign-in"), async () => { await signIn(); await refresh(); });
onClick($("#sign-out"), async () => { await call("/auth/logout", {}); gate(); });
onClick($("#sign-out-all"), async () => { await call("/auth/logout", { everywhere: true }); gate(); });
onClick($("#new-machine"), newMachine);
onClick($("#new-passkey"), addPasskey);
$("#copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("#token").textContent); $("#copy").textContent = "Copied"; }
  catch { $("#copy").textContent = "Select and copy it above"; }
});
$("#token-done").addEventListener("click", () => $("#token-dialog").close());
$("#token-dialog").addEventListener("close", () => { $("#token").textContent = ""; });
if (location.pathname === "/setup" && location.hash.length > 1) gate();
else refresh().catch(showError);
setInterval(() => {
  if (!$("#dash").hidden && !document.hidden && !$("dialog[open]")) refresh().catch(showError);
}, 30000);
