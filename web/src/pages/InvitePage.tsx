import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import Wordmark from "../components/Wordmark";
import { Spinner } from "../components/ui";

/** Invite landing: opening the link only validates it; the invite is consumed when the person taps the button. */
export default function InvitePage() {
  const qc = useQueryClient();
  const [token] = useState(() => new URLSearchParams(location.hash.split("?")[1] ?? "").get("t") ?? "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    // keep the token out of the address bar / history once read
    history.replaceState(null, "", `${location.pathname}${location.search}#/invite`);
  }, []);

  const peek = useQuery({
    queryKey: ["invite-peek", token], queryFn: () => api.peekInvite(token), enabled: !!token, retry: false,
    staleTime: Infinity, gcTime: 0,
  });

  const start = async () => {
    setBusy(true);
    setErr("");
    try {
      await api.redeemInvite(token);
      history.replaceState(null, "", `${location.pathname}${location.search}#/print?welcome=1`);
      await qc.invalidateQueries({ queryKey: ["whoami"] });
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const invalid = !token || peek.isError;
  return (
    <div className="flex min-h-[100dvh] items-center justify-center p-4 pt-[max(1rem,env(safe-area-inset-top))]">
      <div className="w-full max-w-sm space-y-3">
        <div className="sheet-paper space-y-4 p-6 sm:p-8">
          <Wordmark className="text-lg" />
          {peek.isLoading && !invalid && <div className="flex justify-center py-4"><Spinner className="h-6 w-6 text-pencil" /></div>}
          {invalid && (
            <>
              <p role="alert" className="rounded bg-warn-soft p-3 text-sm text-warn-text">
                {peek.error ? (peek.error as Error).message : "Link mời không hợp lệ."} Nhờ chủ máy gửi link mới cho bạn.
              </p>
              <a className="btn-quiet w-full" href="#/login">Đăng nhập bằng mật khẩu</a>
            </>
          )}
          {peek.data && (
            <>
              <div>
                <h1 className="text-xl">Xin chào, {peek.data.name}</h1>
                <p className="mt-1 text-sm text-pencil">Bạn được mời dùng máy in của nhà này. Bấm nút bên dưới để bắt đầu.</p>
              </div>
              {err && <p role="alert" className="text-sm text-err">{err}</p>}
              <button className="btn-primary w-full" onClick={start} disabled={busy}>
                {busy && <Spinner />} Bắt đầu in
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
