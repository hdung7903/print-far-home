import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, Dices, Eye, EyeOff, Loader2 } from "lucide-react";
import { api } from "../api";
import { copyText, cn, randomPassword } from "../util";

export async function copy(text: string, what: string) {
  if (await copyText(text)) toast.success(`Đã sao chép ${what}`);
  else toast.error("Không sao chép được");
}

export function CopyRow({ value, what }: { value: string; what: string }) {
  return (
    <div className="flex items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded bg-sunken px-3 py-2 text-sm">{value}</code>
      <button className="btn-ghost btn-sm" onClick={() => copy(value, what)} aria-label={`Sao chép ${what}`}>
        <Copy className="h-4 w-4" aria-hidden strokeWidth={1.75} />
      </button>
    </div>
  );
}

/** "Truy cập khách (mật khẩu chung)": the v3 shared password, shown as a guest channel next to named people. */
export default function GuestAccess() {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings, refetchInterval: 15000 });
  const [pw, setPw] = useState("");
  const [show, setShow] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["settings"] });

  const save = useMutation({
    mutationFn: () => api.setSharePassword(pw),
    onSuccess: () => { toast.success("Đã lưu mật khẩu chung. Các phiên khách cũ đã bị thu hồi"); setPw(""); setShow(false); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const disable = useMutation({
    mutationFn: api.disableShare,
    onSuccess: () => { toast.success("Đã tắt truy cập khách"); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const revoke = useMutation({
    mutationFn: api.revokeUsers,
    onSuccess: (r) => { toast.success(`Đã thu hồi ${r.revoked} phiên`); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });

  const s = settings.data;
  const tooShort = pw.length > 0 && pw.length < 8;
  if (settings.isLoading) return <Loader2 className="h-5 w-5 animate-spin text-pencil" aria-label="Đang tải" />;
  if (!s) return <p role="alert" className="text-sm text-err">{(settings.error as Error | null)?.message}</p>;

  return (
    <section className="card space-y-4 p-5" aria-labelledby="h-guest">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="h-guest" className="text-lg">Truy cập khách (mật khẩu chung)</h2>
        <span className={cn("badge", s.share_enabled ? "tone-ok" : "tone-mute")}>{s.share_enabled ? "Đang bật" : "Đang tắt"}</span>
      </div>
      <p className="text-sm text-pencil">
        Cách cũ: ai có mật khẩu này đều vào in được, và hiện là "Khách". Nên dùng link mời ở trên để biết ai in gì và đặt hạn mức riêng.
        Đổi hoặc tắt mật khẩu sẽ đăng xuất mọi khách.
      </p>
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (pw.length >= 8) save.mutate(); }}>
        <label htmlFor="share-pw" className="label">{s.share_enabled ? "Mật khẩu mới" : "Đặt mật khẩu"} (tối thiểu 8 ký tự)</label>
        <div className="flex flex-wrap gap-2">
          <div className="relative min-w-[200px] flex-1">
            <input id="share-pw" type={show ? "text" : "password"} autoComplete="new-password" maxLength={200} className="input pr-10 font-mono"
              value={pw} onChange={(e) => setPw(e.target.value)} aria-invalid={tooShort} />
            <button type="button" onClick={() => setShow((v) => !v)} className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-pencil" aria-label={show ? "Ẩn mật khẩu" : "Hiện mật khẩu"}>
              {show ? <EyeOff className="h-4 w-4" aria-hidden /> : <Eye className="h-4 w-4" aria-hidden />}
            </button>
          </div>
          <button type="button" className="btn-ghost" onClick={() => { setPw(randomPassword()); setShow(true); }}>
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
            {s.share_enabled ? "Đổi mật khẩu" : "Bật truy cập khách"}
          </button>
          {s.share_enabled && (
            <button type="button" className="btn-danger" disabled={disable.isPending}
              onClick={() => { if (confirm("Tắt truy cập khách? Mọi khách sẽ bị đăng xuất. Người có link mời vẫn dùng được.")) disable.mutate(); }}>
              Tắt
            </button>
          )}
        </div>
      </form>

      <div className="space-y-2 border-t border-rule pt-4">
        <h3 className="text-sm font-semibold">Phiên khách</h3>
        <p className="text-sm text-pencil">Hiện có <strong>{s.user_sessions}</strong> phiên còn hiệu lực. Mật khẩu không đổi.</p>
        <button className="btn-danger" disabled={revoke.isPending || s.user_sessions === 0}
          onClick={() => { if (confirm(`Thu hồi ${s.user_sessions} phiên khách? Họ phải đăng nhập lại.`)) revoke.mutate(); }}>
          {revoke.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Thu hồi mọi phiên khách
        </button>
      </div>

      <div className="space-y-2 border-t border-rule pt-4">
        <h3 className="text-sm font-semibold">Link trang in</h3>
        {s.public_url ? (
          <>
            <CopyRow value={s.public_url} what="link" />
            <p className="text-sm text-pencil">Gửi link này cùng mật khẩu cho khách cần in.</p>
          </>
        ) : (
          <p className="text-sm text-pencil">Chưa đặt <code>PUBLIC_URL</code> trong file .env của máy chủ nên chưa có link công khai để hiển thị.</p>
        )}
      </div>
    </section>
  );
}
