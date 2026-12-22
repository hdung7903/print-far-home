import { useState } from "react";
import { Printer, Loader2, Lock, ShieldCheck } from "lucide-react";
import { api } from "../api";

export function ShareDisabled() {
  return (
    <div className="flex min-h-screen items-center justify-center p-4">
      <div className="card w-full max-w-sm space-y-3 p-6 text-center">
        <div className="mx-auto w-fit rounded-2xl bg-slate-200 p-3 text-slate-600 dark:bg-slate-800 dark:text-slate-300">
          <Lock className="h-7 w-7" aria-hidden />
        </div>
        <h1 className="text-xl font-semibold">Chủ máy chưa bật chia sẻ in</h1>
        <p className="text-sm text-slate-500 dark:text-slate-400">Vui lòng liên hệ chủ máy để được cấp mật khẩu.</p>
      </div>
    </div>
  );
}

export default function Login({ onDone, admin = false }: { onDone: () => void; admin?: boolean }) {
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
    <div className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-6">
        <div className="flex flex-col items-center gap-2 text-center">
          <div className="rounded-2xl bg-indigo-600 p-3 text-white">
            {admin ? <ShieldCheck className="h-7 w-7" aria-hidden /> : <Printer className="h-7 w-7" aria-hidden />}
          </div>
          <h1 className="text-xl font-semibold">{admin ? "Đăng nhập quản trị" : "Print Far Home"}</h1>
          <p className="text-sm text-slate-500 dark:text-slate-400">
            {admin ? "Nhập APP_PASSWORD trong file .env của máy chủ" : "Nhập mật khẩu do chủ máy cung cấp để in"}
          </p>
        </div>
        <div>
          <label htmlFor="pw" className="label">{admin ? "Mật khẩu quản trị" : "Mật khẩu"}</label>
          <input
            id="pw"
            type="password"
            autoFocus
            autoComplete={admin ? "current-password" : "off"}
            className="input"
            value={pw}
            onChange={(e) => setPw(e.target.value)}
            aria-invalid={!!err}
            aria-describedby={err ? "pw-err" : undefined}
          />
          {err && <p id="pw-err" role="alert" className="mt-1 text-sm text-red-600 dark:text-red-400">{err}</p>}
        </div>
        <button className="btn-primary w-full" disabled={busy || !pw}>
          {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Đăng nhập
        </button>
      </form>
    </div>
  );
}
