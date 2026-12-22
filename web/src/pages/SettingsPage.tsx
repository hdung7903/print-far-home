import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, Dices, Eye, EyeOff, KeyRound, Link2, Loader2, ShieldAlert, Users, Network } from "lucide-react";
import { api } from "../api";
import { copyText, cn, randomPassword } from "../util";

async function copy(text: string, what: string) {
  if (await copyText(text)) toast.success(`Đã sao chép ${what}`);
  else toast.error("Không sao chép được");
}

function CopyRow({ value, what }: { value: string; what: string }) {
  return (
    <div className="flex items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded-lg bg-slate-100 px-3 py-2 text-sm dark:bg-slate-800">{value}</code>
      <button className="btn-ghost !min-h-[36px] !px-3" onClick={() => copy(value, what)} aria-label={`Sao chép ${what}`}>
        <Copy className="h-4 w-4" aria-hidden />
      </button>
    </div>
  );
}

export default function SettingsPage() {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings, refetchInterval: 15000 });
  const [pw, setPw] = useState("");
  const [show, setShow] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["settings"] });

  const save = useMutation({
    mutationFn: () => api.setSharePassword(pw),
    onSuccess: () => {
      toast.success("Đã lưu mật khẩu chia sẻ. Các phiên người dùng cũ đã bị thu hồi");
      setPw("");
      setShow(false);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const disable = useMutation({
    mutationFn: api.disableShare,
    onSuccess: () => { toast.success("Đã tắt chia sẻ in"); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const revoke = useMutation({
    mutationFn: api.revokeUsers,
    onSuccess: (r) => { toast.success(`Đã thu hồi ${r.revoked} phiên`); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });

  const s = settings.data;
  const tooShort = pw.length > 0 && pw.length < 8;

  const gen = () => {
    setPw(randomPassword());
    setShow(true);
  };

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">Cài đặt</h1>
      {settings.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
      {settings.isError && <p role="alert" className="text-sm text-red-600">{(settings.error as Error).message}</p>}

      {s && (
        <>
          <section className="card space-y-4 p-5" aria-labelledby="h-share">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 id="h-share" className="flex items-center gap-2 text-lg font-semibold">
                <KeyRound className="h-5 w-5 text-indigo-600" aria-hidden /> Mật khẩu chia sẻ
              </h2>
              <span className={cn("badge", s.share_enabled
                ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
                : "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300")}>
                {s.share_enabled ? "Đang bật chia sẻ" : "Chưa bật chia sẻ"}
              </span>
            </div>
            <p className="text-sm text-slate-500 dark:text-slate-400">
              Người dùng bên ngoài dùng mật khẩu này để tải file lên và in. Họ chỉ thấy lệnh in của chính mình.
              Đổi hoặc tắt mật khẩu sẽ đăng xuất mọi người dùng.
            </p>
            <form
              className="space-y-2"
              onSubmit={(e) => { e.preventDefault(); if (pw.length >= 8) save.mutate(); }}
            >
              <label htmlFor="share-pw" className="label">{s.share_enabled ? "Mật khẩu mới" : "Đặt mật khẩu"} (tối thiểu 8 ký tự)</label>
              <div className="flex flex-wrap gap-2">
                <div className="relative min-w-[200px] flex-1">
                  <input
                    id="share-pw"
                    type={show ? "text" : "password"}
                    autoComplete="new-password"
                    maxLength={200}
                    className="input pr-10 font-mono"
                    value={pw}
                    onChange={(e) => setPw(e.target.value)}
                    aria-invalid={tooShort}
                  />
                  <button
                    type="button"
                    onClick={() => setShow((v) => !v)}
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-slate-500"
                    aria-label={show ? "Ẩn mật khẩu" : "Hiện mật khẩu"}
                  >
                    {show ? <EyeOff className="h-4 w-4" aria-hidden /> : <Eye className="h-4 w-4" aria-hidden />}
                  </button>
                </div>
                <button type="button" className="btn-ghost" onClick={gen}>
                  <Dices className="h-4 w-4" aria-hidden /> Tạo ngẫu nhiên
                </button>
                <button type="button" className="btn-ghost" disabled={!pw} onClick={() => copy(pw, "mật khẩu")}>
                  <Copy className="h-4 w-4" aria-hidden /> Sao chép
                </button>
              </div>
              {tooShort && <p role="alert" className="text-sm text-red-600 dark:text-red-400">Mật khẩu cần ít nhất 8 ký tự</p>}
              <div className="flex flex-wrap gap-2 pt-1">
                <button className="btn-primary" disabled={pw.length < 8 || save.isPending}>
                  {save.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
                  {s.share_enabled ? "Đổi mật khẩu" : "Bật chia sẻ"}
                </button>
                {s.share_enabled && (
                  <button
                    type="button"
                    className="btn-danger"
                    disabled={disable.isPending}
                    onClick={() => { if (confirm("Tắt chia sẻ in? Mọi người dùng sẽ bị đăng xuất và không thể in cho đến khi bạn bật lại.")) disable.mutate(); }}
                  >
                    Tắt chia sẻ
                  </button>
                )}
              </div>
            </form>
          </section>

          <section className="card space-y-3 p-5" aria-labelledby="h-revoke">
            <h2 id="h-revoke" className="flex items-center gap-2 text-lg font-semibold">
              <Users className="h-5 w-5 text-indigo-600" aria-hidden /> Phiên người dùng
            </h2>
            <p className="text-sm text-slate-500 dark:text-slate-400">
              Hiện có <strong>{s.user_sessions}</strong> phiên người dùng còn hiệu lực. Mật khẩu chia sẻ không đổi.
            </p>
            <button
              className="btn-danger"
              disabled={revoke.isPending || s.user_sessions === 0}
              onClick={() => { if (confirm(`Thu hồi ${s.user_sessions} phiên người dùng? Họ phải đăng nhập lại.`)) revoke.mutate(); }}
            >
              {revoke.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Thu hồi mọi phiên người dùng
            </button>
          </section>

          <section className="card space-y-3 p-5" aria-labelledby="h-link">
            <h2 id="h-link" className="flex items-center gap-2 text-lg font-semibold">
              <Link2 className="h-5 w-5 text-indigo-600" aria-hidden /> Link chia sẻ
            </h2>
            {s.public_url ? (
              <>
                <CopyRow value={s.public_url} what="link" />
                <p className="text-sm text-slate-500 dark:text-slate-400">
                  Gửi link này cùng mật khẩu chia sẻ cho người cần in.
                </p>
              </>
            ) : (
              <p className="text-sm text-slate-500 dark:text-slate-400">
                Chưa đặt <code>PUBLIC_URL</code> trong file .env của máy chủ nên không có link công khai để hiển thị.
              </p>
            )}
          </section>

          <section className="card space-y-3 p-5" aria-labelledby="h-admin">
            <h2 id="h-admin" className="flex items-center gap-2 text-lg font-semibold">
              <Network className="h-5 w-5 text-indigo-600" aria-hidden /> Truy cập quản trị
            </h2>
            <p className="text-sm text-slate-500 dark:text-slate-400">
              Trang quản trị chỉ mở được từ máy chủ này hoặc từ thiết bị cùng mạng Tailscale. Người ngoài mở link công khai chỉ thấy trang in.
            </p>
            {s.admin_urls.length > 0 ? (
              <ul className="space-y-2">
                {s.admin_urls.map((u) => <li key={u}><CopyRow value={u} what="địa chỉ" /></li>)}
              </ul>
            ) : (
              <p role="status" className="text-sm text-amber-700 dark:text-amber-300">Chưa có địa chỉ quản trị nào đang hoạt động.</p>
            )}
            <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto,1fr]">
              <dt className="text-slate-500 dark:text-slate-400">Tailscale</dt>
              <dd>{s.tailscale.detected ? "Đã phát hiện" : "Chưa phát hiện"}</dd>
              {s.tailscale.ips.length > 0 && (<><dt className="text-slate-500 dark:text-slate-400">IP</dt><dd className="break-all font-mono">{s.tailscale.ips.join(", ")}</dd></>)}
              {s.tailscale.dns_name && (<><dt className="text-slate-500 dark:text-slate-400">Tên máy</dt><dd className="break-all font-mono">{s.tailscale.dns_name}</dd></>)}
              <dt className="text-slate-500 dark:text-slate-400">Cổng quản trị</dt>
              <dd>{s.admin_port ? s.admin_port : "Tắt"}</dd>
            </dl>
            <p role="note" className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-300">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              Không mở cổng quản trị{s.admin_port ? ` ${s.admin_port}` : " (mặc định 8081)"} ra Internet và không đặt reverse proxy trỏ vào cổng này.
            </p>
          </section>
        </>
      )}
    </div>
  );
}
