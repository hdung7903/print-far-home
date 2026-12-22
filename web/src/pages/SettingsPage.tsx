import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, Dices, Eye, EyeOff, Loader2, ShieldAlert } from "lucide-react";
import { api } from "../api";
import { copyText, cn, randomPassword, relTime, SHORTCUT_RE } from "../util";

async function copy(text: string, what: string) {
  if (await copyText(text)) toast.success(`Đã sao chép ${what}`);
  else toast.error("Không sao chép được");
}

function CopyRow({ value, what }: { value: string; what: string }) {
  return (
    <div className="flex items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded-lg bg-sunken px-3 py-2 text-sm">{value}</code>
      <button className="btn-ghost btn-sm" onClick={() => copy(value, what)} aria-label={`Sao chép ${what}`}>
        <Copy className="h-4 w-4" aria-hidden />
      </button>
    </div>
  );
}

function ShortcutSection() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [val, setVal] = useState<string | null>(null);
  const cur = me.data?.shortcut_url ?? "";
  const v = val ?? cur;
  const bad = v.trim() !== "" && !SHORTCUT_RE.test(v.trim());
  const save = useMutation({
    mutationFn: () => api.setShortcutUrl(v.trim()),
    onSuccess: () => { toast.success(v.trim() ? "Đã lưu link phím tắt" : "Đã xóa link phím tắt"); setVal(null); qc.invalidateQueries({ queryKey: ["me"] }); qc.invalidateQueries({ queryKey: ["setup"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <section className="card space-y-3 p-5" aria-labelledby="h-shortcut">
      <h2 id="h-shortcut" className="text-lg">Phím tắt iPhone</h2>
      <p className="text-sm text-muted">
        Dán link iCloud của phím tắt "In với Print Far Home" để người dùng iPhone cài ở trang Thêm vào iPhone.
        Cách tạo phím tắt nằm trong <code>docs/ios-shortcut.md</code>.
      </p>
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (!bad) save.mutate(); }}>
        <label htmlFor="sc-url" className="label">Link iCloud (để trống để xóa)</label>
        <div className="flex flex-wrap gap-2">
          <input id="sc-url" className={cn("input min-w-[220px] flex-1", bad && "!border-err")} placeholder="https://www.icloud.com/shortcuts/..." value={v}
            inputMode="url" autoCapitalize="off" spellCheck={false} onChange={(e) => setVal(e.target.value)} aria-invalid={bad} aria-describedby={bad ? "sc-err" : undefined} />
          <button className="btn-primary" disabled={bad || save.isPending || v.trim() === cur}>
            {save.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Lưu
          </button>
        </div>
        {bad && <p id="sc-err" role="alert" className="text-xs text-err">Link phải có dạng https://www.icloud.com/shortcuts/&lt;mã&gt;</p>}
      </form>
    </section>
  );
}

function TokensSection() {
  const qc = useQueryClient();
  const tokens = useQuery({ queryKey: ["admin-tokens"], queryFn: api.adminTokens });
  const del = useMutation({
    mutationFn: api.deleteAdminToken,
    onSuccess: () => { toast.success("Đã thu hồi mã"); qc.invalidateQueries({ queryKey: ["admin-tokens"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <section className="card space-y-3 p-5" aria-labelledby="h-tokens">
      <h2 id="h-tokens" className="text-lg">Mã cá nhân</h2>
      <p className="text-sm text-muted">Mã dùng cho Phím tắt iPhone. Đổi mật khẩu chia sẻ sẽ thu hồi mọi mã của người dùng.</p>
      {tokens.isLoading && <Loader2 className="h-4 w-4 animate-spin text-muted" aria-label="Đang tải" />}
      {tokens.isError && <p role="alert" className="text-sm text-err">{(tokens.error as Error).message}</p>}
      {tokens.data?.length === 0 && <p className="text-sm text-muted">Chưa có mã nào.</p>}
      {!!tokens.data?.length && (
        <ul className="divide-y divide-line border-t border-line">
          {tokens.data.map((t) => (
            <li key={t.id} className="flex items-center gap-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{t.label} <span className="ml-1 text-xs font-normal text-muted">{t.role === "admin" ? "quản trị" : "người dùng"}</span></div>
                <div className="text-xs text-muted">Tạo {relTime(t.created_at)} · {t.last_used_at ? `dùng ${relTime(t.last_used_at)}` : "chưa dùng"}</div>
              </div>
              <button className="btn-danger btn-sm" disabled={del.isPending && del.variables === t.id}
                onClick={() => { if (confirm(`Thu hồi mã "${t.label}"?`)) del.mutate(t.id); }}>Thu hồi</button>
            </li>
          ))}
        </ul>
      )}
    </section>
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
      <h1 className="text-xl">Cài đặt</h1>
      {settings.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
      {settings.isError && <p role="alert" className="text-sm text-err">{(settings.error as Error).message}</p>}

      {s && (
        <>
          <section className="card space-y-4 p-5" aria-labelledby="h-share">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 id="h-share" className="text-lg">
                Mật khẩu chia sẻ
              </h2>
              <span className={cn("badge", s.share_enabled
                ? "bg-ok-soft text-ok"
                : "bg-sunken text-ink")}>
                {s.share_enabled ? "Đang bật chia sẻ" : "Chưa bật chia sẻ"}
              </span>
            </div>
            <p className="text-sm text-muted">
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
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-muted"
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
              {tooShort && <p role="alert" className="text-sm text-err">Mật khẩu cần ít nhất 8 ký tự</p>}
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
            <h2 id="h-revoke" className="text-lg">
              Phiên người dùng
            </h2>
            <p className="text-sm text-muted">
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
            <h2 id="h-link" className="text-lg">
              Link chia sẻ
            </h2>
            {s.public_url ? (
              <>
                <CopyRow value={s.public_url} what="link" />
                <p className="text-sm text-muted">
                  Gửi link này cùng mật khẩu chia sẻ cho người cần in.
                </p>
              </>
            ) : (
              <p className="text-sm text-muted">
                Chưa đặt <code>PUBLIC_URL</code> trong file .env của máy chủ nên không có link công khai để hiển thị.
              </p>
            )}
          </section>


          <ShortcutSection />
          <TokensSection />

          <section className="card space-y-3 p-5" aria-labelledby="h-admin">
            <h2 id="h-admin" className="text-lg">
              Truy cập quản trị
            </h2>
            <p className="text-sm text-muted">
              Trang quản trị chỉ mở được từ máy chủ này hoặc từ thiết bị cùng mạng Tailscale. Người ngoài mở link công khai chỉ thấy trang in.
            </p>
            {s.admin_urls.length > 0 ? (
              <ul className="space-y-2">
                {s.admin_urls.map((u) => <li key={u}><CopyRow value={u} what="địa chỉ" /></li>)}
              </ul>
            ) : (
              <p role="status" className="text-sm text-warn">Chưa có địa chỉ quản trị nào đang hoạt động.</p>
            )}
            <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto,1fr]">
              <dt className="text-muted">Tailscale</dt>
              <dd>{s.tailscale.detected ? "Đã phát hiện" : "Chưa phát hiện"}</dd>
              {s.tailscale.ips.length > 0 && (<><dt className="text-muted">IP</dt><dd className="break-all font-mono">{s.tailscale.ips.join(", ")}</dd></>)}
              {s.tailscale.dns_name && (<><dt className="text-muted">Tên máy</dt><dd className="break-all font-mono">{s.tailscale.dns_name}</dd></>)}
              <dt className="text-muted">Cổng quản trị</dt>
              <dd>{s.admin_port ? s.admin_port : "Tắt"}</dd>
            </dl>
            <p role="note" className="flex items-start gap-2 rounded bg-warn-soft p-3 text-sm text-warn">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              Không mở cổng quản trị{s.admin_port ? ` ${s.admin_port}` : " (mặc định 8081)"} ra Internet và không đặt reverse proxy trỏ vào cổng này.
            </p>
          </section>
        </>
      )}
    </div>
  );
}
