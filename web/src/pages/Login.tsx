import { useEffect, useRef, useState } from "react";
import { Fingerprint } from "lucide-react";
import { api } from "../api";
import Wordmark from "../components/Wordmark";
import { Spinner } from "../components/ui";
import { clearLocalPasskey, conditionalAvailable, loginWithPasskey, passkeyErrorText, passkeysUsable } from "../passkey";
import type { WhoAmI } from "../types";

function InviteInvalid() {
  return (
    <p role="alert" className="rounded bg-warn-soft p-3 text-sm text-warn-text">
      Link mời không dùng được. Có thể link đã hết hạn, hết lượt dùng hoặc bị thu hồi. Nhờ chủ máy gửi link mới cho bạn.
    </p>
  );
}

export function ShareDisabled({ inviteInvalid = false }: { inviteInvalid?: boolean }) {
  return (
    <div className="flex min-h-[100dvh] items-center justify-center p-4">
      <div className="w-full max-w-sm space-y-3">
        <div className="sheet-paper space-y-3 p-6 sm:p-8">
          <Wordmark className="text-lg" />
          {inviteInvalid && <InviteInvalid />}
          <h1 className="text-xl">Chủ máy chưa bật chia sẻ in</h1>
          <p className="text-sm text-pencil">Nhờ chủ máy gửi cho bạn link mời mới, hoặc bật chia sẻ bằng mật khẩu, rồi tải lại trang này.</p>
        </div>
      </div>
    </div>
  );
}

const STALE = "Passkey này không còn dùng được trên máy chủ. Hãy đăng nhập bằng mật khẩu, rồi lưu passkey mới.";

/** Friendly message for a failed passkey sign-in; forgets the local "has a passkey" flag when the server no longer knows it. */
function failText(e: unknown): string {
  if ((e as { stale?: boolean })?.stale) {
    clearLocalPasskey();
    return STALE;
  }
  return passkeyErrorText(e);
}

export default function Login({ onDone, admin = false, inviteInvalid = false, who }: { onDone: () => void; admin?: boolean; inviteInvalid?: boolean; who?: WhoAmI }) {
  const [pw, setPw] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [pkBusy, setPkBusy] = useState(false);
  const usable = !admin && passkeysUsable(who);
  const ctl = useRef<AbortController | null>(null);

  // Autofill UI ("autocomplete=username webauthn"): pending until the person picks a passkey from the keyboard bar.
  // After a failure (stale credential, server error) the conditional request is armed once more, after a short
  // delay and with a fresh AbortController, so the keyboard bar offers passkeys again. At most one re-arm per
  // mount (a failed re-arm does not loop), never after an AbortError (cancelled / superseded by the button / unmounted).
  useEffect(() => {
    if (!usable) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const arm = (rearmed: boolean) => {
      const ac = new AbortController();
      ctl.current = ac;
      conditionalAvailable().then((ok) => {
        if (!ok || stopped || ac.signal.aborted) return;
        loginWithPasskey({ conditional: true, signal: ac.signal }).then(onDone).catch((e) => {
          const n = (e as { name?: string })?.name;
          if (n === "AbortError" || n === "NotAllowedError" || stopped || ac.signal.aborted) return; // cancelled or superseded by the button
          setErr(failText(e));
          if (!rearmed) timer = setTimeout(() => { if (!stopped && !ac.signal.aborted) arm(true); }, 1500); // a failed re-arm does not loop
        });
      });
    };
    arm(false);
    return () => { stopped = true; clearTimeout(timer); ctl.current?.abort(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [usable]);

  const passkey = async () => {
    ctl.current?.abort(); // a pending conditional request would block the modal one
    setPkBusy(true);
    setErr("");
    try {
      await loginWithPasskey();
      onDone();
    } catch (e2) {
      setErr(failText(e2));
    } finally {
      setPkBusy(false);
    }
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      await api.login(pw);
      onDone();
    } catch (e2) {
      setErr((e2 as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-[100dvh] items-center justify-center p-4 pt-[max(1rem,env(safe-area-inset-top))]">
      <form onSubmit={submit} className="w-full max-w-sm">
        <div className="sheet-paper space-y-4 p-6 sm:p-8">
          <Wordmark className="text-lg" />
          {inviteInvalid && !admin && <InviteInvalid />}
          <div>
            <h1 className="text-xl">{admin ? "Đăng nhập quản trị" : "Đăng nhập để in"}</h1>
            <p className="mt-1 text-sm text-pencil">
              {admin ? "Nhập APP_PASSWORD trong file .env của máy chủ." : "Có link mời? Mở link đó là vào được. Nếu không, nhập mật khẩu do chủ máy cung cấp."}
            </p>
          </div>
          {usable && (
            <>
              <button type="button" className="btn-primary w-full !min-h-[52px] !text-base" onClick={passkey} disabled={pkBusy || busy}>
                {pkBusy ? <Spinner /> : <Fingerprint className="h-5 w-5" aria-hidden strokeWidth={1.75} />} Đăng nhập bằng passkey (Face ID / vân tay)
              </button>
              <p className="text-center text-xs text-pencil">hoặc dùng mật khẩu</p>
            </>
          )}
          <div>
            <label htmlFor="pw" className="label">{admin ? "Mật khẩu quản trị" : "Mật khẩu"}</label>
            <input
              id="pw" type="password" autoFocus={!usable} autoComplete={admin ? "current-password" : usable ? "username webauthn" : "off"}
              className="input !text-base" value={pw} onChange={(e) => setPw(e.target.value)}
              aria-invalid={!!err} aria-describedby={err ? "pw-err" : undefined}
            />
            {err && <p id="pw-err" role="alert" className="mt-1 text-sm text-err">{err}</p>}
          </div>
          <button className="btn-primary w-full" disabled={busy || !pw}>
            {busy && <Spinner />} Đăng nhập
          </button>
        </div>
      </form>
    </div>
  );
}
