// DollarGuru console passkeys (M0.4 flows, M0.8 step-up). Plain WebAuthn, base64url JSON.
"use strict";

const b64u = {
  toBytes: (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0)),
  fromBytes: (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""),
};

const say = (text) => { const el = document.getElementById("status"); if (el) el.textContent = text; };

function csrfHeader() {
  const raw = document.body.getAttribute("hx-headers");
  try { return raw ? JSON.parse(raw) : {}; } catch { return {}; }
}

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...csrfHeader() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw new Error((data && data.message) || `request failed (${response.status})`);
  return data;
}

function credentialJSON(cred) {
  const r = cred.response;
  const out = { id: cred.id, rawId: b64u.fromBytes(cred.rawId), type: cred.type, clientExtensionResults: cred.getClientExtensionResults(), response: { clientDataJSON: b64u.fromBytes(r.clientDataJSON) } };
  if (r.attestationObject) {
    out.response.attestationObject = b64u.fromBytes(r.attestationObject);
    out.response.transports = r.getTransports ? r.getTransports() : [];
  } else {
    out.response.authenticatorData = b64u.fromBytes(r.authenticatorData);
    out.response.signature = b64u.fromBytes(r.signature);
    if (r.userHandle) out.response.userHandle = b64u.fromBytes(r.userHandle);
  }
  return out;
}

async function assertion(optionsPath) {
  const options = await post(optionsPath);
  options.challenge = b64u.toBytes(options.challenge);
  (options.allowCredentials || []).forEach((c) => { c.id = b64u.toBytes(c.id); });
  return credentialJSON(await navigator.credentials.get({ publicKey: options }));
}

// Only console paths: the server checks the same rule.
const safeNext = (v) => (v && v.startsWith("/console") && !v.includes("//") ? v : "/console");

async function passkeySignIn(button) {
  try {
    await post("/v1/console/auth/verify", { credential: await assertion("/v1/console/auth/options") });
    window.location.assign(safeNext(button.dataset.next));
  } catch (err) { say(`Passkey sign-in failed: ${err.message}`); }
}

async function stepUp(button) {
  try {
    await post("/v1/console/step-up/verify", { credential: await assertion("/v1/console/step-up/options") });
    window.location.assign(safeNext(button.dataset.next));
  } catch (err) { say(`Could not confirm: ${err.message}`); }
}

async function addPasskey() {
  try {
    const options = await post("/v1/console/passkeys/options");
    options.challenge = b64u.toBytes(options.challenge);
    options.user.id = b64u.toBytes(options.user.id);
    (options.excludeCredentials || []).forEach((c) => { c.id = b64u.toBytes(c.id); });
    const cred = await navigator.credentials.create({ publicKey: options });
    const name = (document.getElementById("passkey-name") || {}).value || "Passkey";
    await post("/v1/console/passkeys/verify", { credential: credentialJSON(cred), name });
    window.location.reload();
  } catch (err) { say(`Could not add a passkey: ${err.message}`); }
}

document.addEventListener("DOMContentLoaded", () => {
  const bind = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", () => fn(el)); };
  bind("passkey-sign-in", passkeySignIn);
  bind("passkey-step-up", stepUp);
  bind("passkey-add", addPasskey);
});
