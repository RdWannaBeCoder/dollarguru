// DollarGuru console sign-in (M0.4). Plain WebAuthn with base64url JSON; no third-party code.
"use strict";

const b64u = {
  toBytes: (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0)),
  fromBytes: (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""),
};

const say = (text) => { document.getElementById("status").textContent = text; };

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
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

async function passkeySignIn() {
  try {
    const options = await post("/v1/console/auth/options");
    options.challenge = b64u.toBytes(options.challenge);
    (options.allowCredentials || []).forEach((c) => { c.id = b64u.toBytes(c.id); });
    const cred = await navigator.credentials.get({ publicKey: options });
    await post("/v1/console/auth/verify", { credential: credentialJSON(cred) });
    say("Signed in.");
  } catch (err) { say(`Passkey sign-in failed: ${err.message}`); }
}

async function listPasskeys() {
  const response = await fetch("/v1/console/passkeys", { credentials: "same-origin" });
  const list = document.getElementById("list");
  list.textContent = "";
  if (!response.ok) { say("Sign in to see your passkeys."); return; }
  for (const p of await response.json()) {
    const item = document.createElement("li");
    item.textContent = `${p.name} (added ${p.created_at.slice(0, 10)}) `;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", async () => {
      const r = await fetch(`/v1/console/passkeys/${p.id}`, { method: "DELETE", credentials: "same-origin" });
      say(r.ok ? "Removed." : "Could not remove it.");
      listPasskeys();
    });
    item.appendChild(remove);
    list.appendChild(item);
  }
}

async function addPasskey() {
  try {
    const options = await post("/v1/console/passkeys/options");
    options.challenge = b64u.toBytes(options.challenge);
    options.user.id = b64u.toBytes(options.user.id);
    (options.excludeCredentials || []).forEach((c) => { c.id = b64u.toBytes(c.id); });
    const cred = await navigator.credentials.create({ publicKey: options });
    await post("/v1/console/passkeys/verify", { credential: credentialJSON(cred), name: document.getElementById("name").value || "Passkey" });
    say("Passkey added.");
    listPasskeys();
  } catch (err) { say(`Could not add a passkey: ${err.message}`); }
}

document.addEventListener("DOMContentLoaded", () => {
  const page = document.body.dataset.page;
  if (page === "sign-in") document.getElementById("passkey").addEventListener("click", passkeySignIn);
  if (page === "passkeys") {
    document.getElementById("add").addEventListener("click", addPasskey);
    listPasskeys();
  }
});
