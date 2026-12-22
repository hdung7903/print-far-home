import { useState } from "react";
import { api } from "../api";
import Wordmark from "../components/Wordmark";
import { Spinner } from "../components/ui";

function InviteInvalid() {
  return (
    <p role="alert" className="rounded bg-warn-soft p-3 text-sm text-warn">
      Link mời không dùng được. Có thể link đã hết hạn, hết lượt dùng hoặc bị thu hồi. Nhờ chủ máy gửi link mới cho bạn.
    </p>
  );
}

export function ShareDisabled({ inviteInvalid = false }: { inviteInvalid?: boolean }) {
  return (
    <div className="flex min-h-[100dvh] items-center justify-center p-4">
      <div className="w-full max-w-sm space-y-3">
        <Wordmark className="text-lg" />
        <div className="card space-y-3 p-5">
          {inviteInvalid && <InviteInvalid />}
          <h1 className="text-xl">Chủ máy chưa bật chia sẻ in</h1>
          <p className="text-sm text-muted">Nhờ chủ máy gửi cho bạn link mời mới, hoặc bật chia sẻ bằng mật khẩu, rồi tải lại trang này.</p>
        </div>
      </div>
    </div>
  );
}

export default function Login({ onDone, admin = false, inviteInvalid = false }: { onDone: () => void; admin?: boolean; inviteInvalid?: boolean }) {
  const [pw, setPw] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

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
      <form onSubmit={submit} className="w-full max-w-sm space-y-3">
        <Wordmark className="text-lg" />
        <div className="card space-y-4 p-5">
          {inviteInvalid && !admin && <InviteInvalid />}
          <div>
            <h1 className="text-xl">{admin ? "Đăng nhập quản trị" : "Đăng nhập để in"}</h1>
            <p className="mt-1 text-sm text-muted">
              {admin ? "Nhập APP_PASSWORD trong file .env của máy chủ." : "Có link mời? Mở link đó là vào được. Nếu không, nhập mật khẩu do chủ máy cung cấp."}
            </p>
          </div>
          <div>
            <label htmlFor="pw" className="label">{admin ? "Mật khẩu quản trị" : "Mật khẩu"}</label>
            <input
              id="pw" type="password" autoFocus autoComplete={admin ? "current-password" : "off"}
              className="input" value={pw} onChange={(e) => setPw(e.target.value)}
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
