import { api } from "./api";
import type { WhoAmI } from "./types";

/** Native WebAuthn helpers (no library): base64url <-> ArrayBuffer and the two ceremonies. */
const FLAG = "pfh.passkey";           // this device has a passkey for this site
const DISMISSED = "pfh.passkey.nudge"; // the "save a passkey" prompt was dismissed

export const b64uToBuf = (s: string): ArrayBuffer => {
  const b = atob(s.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(s.length / 4) * 4, "="));
  const out = new Uint8Array(b.length);
  for (let i = 0; i < b.length; i++) out[i] = b.charCodeAt(i);
  return out.buffer;
};
export const bufToB64u = (buf: ArrayBuffer): string => {
  let s = "";
  for (const c of new Uint8Array(buf)) s += String.fromCharCode(c);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
};

type Desc = { id: string; type: "public-key"; transports?: AuthenticatorTransport[] };
const toDescs = (l?: { id: string; type: "public-key"; transports?: string[] }[]): PublicKeyCredentialDescriptor[] | undefined =>
  l?.map((c) => ({ ...(c as Desc), id: b64uToBuf(c.id) }) as PublicKeyCredentialDescriptor);

/** The site can use passkeys here: server configured, browser capable, and we are on the host the passkeys belong to. */
export function passkeysUsable(who?: Pick<WhoAmI, "passkeys" | "passkey_rp_id"> | null): boolean {
  return !!who?.passkeys && !!window.PublicKeyCredential && window.isSecureContext && location.hostname === who.passkey_rp_id;
}
export const hasLocalPasskey = () => localStorage.getItem(FLAG) === "1";
export const markLocalPasskey = () => localStorage.setItem(FLAG, "1");
export const clearLocalPasskey = () => localStorage.removeItem(FLAG);
export const nudgeDismissed = () => localStorage.getItem(DISMISSED) === "1";
export const dismissNudge = () => localStorage.setItem(DISMISSED, "1");

/** Turn a DOMException from the browser into a short Vietnamese message ("" = the person just cancelled). */
export function passkeyErrorText(e: unknown): string {
  const name = (e as { name?: string })?.name;
  if (name === "NotAllowedError" || name === "AbortError") return "";
  if (name === "InvalidStateError") return "Thiết bị này đã có passkey cho trang này rồi.";
  if (name === "SecurityError") return "Trình duyệt không cho dùng passkey ở địa chỉ này. Hãy mở trang bằng địa chỉ công khai (https).";
  if (name === "NotSupportedError") return "Thiết bị này chưa hỗ trợ passkey.";
  return (e as Error)?.message || "Không dùng được passkey";
}

export async function registerPasskey(): Promise<void> {
  const o = await api.passkeyRegisterOptions();
  const cred = (await navigator.credentials.create({
    publicKey: {
      ...o,
      challenge: b64uToBuf(o.challenge),
      user: { ...o.user!, id: b64uToBuf(o.user!.id) },
      excludeCredentials: toDescs(o.excludeCredentials),
    } as PublicKeyCredentialCreationOptions,
  })) as PublicKeyCredential | null;
  if (!cred) throw new DOMException("cancelled", "NotAllowedError");
  const r = cred.response as AuthenticatorAttestationResponse;
  await api.passkeyRegisterVerify({
    id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type, clientExtensionResults: cred.getClientExtensionResults(),
    response: {
      clientDataJSON: bufToB64u(r.clientDataJSON), attestationObject: bufToB64u(r.attestationObject),
      transports: r.getTransports?.() ?? [],
    },
  });
  markLocalPasskey();
}

/** Username-less sign in. With `conditional` the browser offers the passkey in the autofill list and the promise
 *  stays pending until the person picks one (or `signal` aborts). */
export async function loginWithPasskey(opts: { conditional?: boolean; signal?: AbortSignal } = {}): Promise<void> {
  const o = await api.passkeyLoginOptions();
  const cred = (await navigator.credentials.get({
    publicKey: { ...o, challenge: b64uToBuf(o.challenge), allowCredentials: toDescs(o.allowCredentials) } as PublicKeyCredentialRequestOptions,
    mediation: opts.conditional ? ("conditional" as CredentialMediationRequirement) : undefined,
    signal: opts.signal,
  })) as PublicKeyCredential | null;
  if (!cred) throw new DOMException("cancelled", "NotAllowedError");
  const r = cred.response as AuthenticatorAssertionResponse;
  await api.passkeyLoginVerify({
    id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type, clientExtensionResults: cred.getClientExtensionResults(),
    response: {
      clientDataJSON: bufToB64u(r.clientDataJSON), authenticatorData: bufToB64u(r.authenticatorData),
      signature: bufToB64u(r.signature), userHandle: r.userHandle ? bufToB64u(r.userHandle) : null,
    },
  });
  markLocalPasskey();
}

export async function conditionalAvailable(): Promise<boolean> {
  try {
    return !!(await PublicKeyCredential.isConditionalMediationAvailable?.());
  } catch {
    return false;
  }
}
