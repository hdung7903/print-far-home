import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ChevronLeft, ChevronRight, Loader2, ShieldAlert } from "lucide-react";
import { api } from "../api";
import { cn, relTime, SHORTCUT_RE } from "../util";
import { CopyRow } from "../components/GuestAccess";
import PushToggle from "../components/PushToggle";
import AuditLog from "../components/AuditLog";
import BackupRestore from "../components/BackupRestore";
import AgentUpdateToggle from "../components/AgentUpdateToggle";
import { Field, Seg, Spinner, Switch } from "../components/ui";
import { go, useHashParams } from "../route";
import type { Policy, Duplex } from "../types";

function ShortcutField({ id, label, current, save }: { id: string; label: string; current: string; save: (url: string) => Promise<unknown> }) {
  const qc = useQueryClient();
  const [val, setVal] = useState<string | null>(null);
  const v = val ?? current;
  const bad = v.trim() !== "" && !SHORTCUT_RE.test(v.trim());
  const mut = useMutation({
    mutationFn: () => save(v.trim()),
    onSuccess: () => { toast.success(v.trim() ? "Đã lưu link phím tắt" : "Đã xóa link phím tắt"); setVal(null); qc.invalidateQueries({ queryKey: ["me"] }); qc.invalidateQueries({ queryKey: ["setup"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (!bad) mut.mutate(); }}>
      <label htmlFor={id} className="label">{label}</label>
      <div className="flex flex-wrap gap-2">
        <input id={id} className={cn("input min-w-[220px] flex-1", bad && "!border-err")} placeholder="https://www.icloud.com/shortcuts/..." value={v}
          inputMode="url" autoCapitalize="off" spellCheck={false} onChange={(e) => setVal(e.target.value)} aria-invalid={bad} aria-describedby={bad ? `${id}-err` : undefined} />
        <button className="btn-primary" disabled={bad || mut.isPending || v.trim() === current}>
          {mut.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Lưu
        </button>
      </div>
      {bad && <p id={`${id}-err`} role="alert" className="text-xs text-err">Link phải có dạng https://www.icloud.com/shortcuts/&lt;mã&gt;</p>}
    </form>
  );
}

function ShortcutSection() {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  return (
    <section className="card space-y-3 p-5" aria-labelledby="h-shortcut">
      <h2 id="h-shortcut" className="text-lg">Phím tắt iPhone</h2>
      <p className="text-sm text-pencil">
        Dán link iCloud của hai phím tắt "In file" và "In link" để người dùng iPhone cài ở trang Thêm vào iPhone.
        Cách tạo phím tắt nằm trong <code>docs/ios-shortcut.md</code>.
      </p>
      <ShortcutField key={`f${me.data?.shortcut_url ?? ""}`} id="sc-url" label="Link iCloud phím tắt In file (để trống để xóa)" current={me.data?.shortcut_url ?? ""} save={api.setShortcutUrl} />
      <ShortcutField key={`l${me.data?.shortcut_link_url ?? ""}`} id="sc-link-url" label="Link iCloud phím tắt In link (để trống để xóa)" current={me.data?.shortcut_link_url ?? ""} save={api.setShortcutLinkUrl} />
      <p role="note" className="rounded bg-warn-soft px-3 py-2 text-sm text-warn-text">Chỉ dán link phím tắt có hỏi mã cá nhân khi cài. Không chia sẻ phím tắt tự tạo theo hướng dẫn (nó chứa mã của bạn).</p>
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
      <p className="text-sm text-pencil">Mã dùng cho Phím tắt iPhone. Đổi mật khẩu chia sẻ sẽ thu hồi mọi mã của người dùng.</p>
      {tokens.isLoading && <Loader2 className="h-4 w-4 animate-spin text-pencil" aria-label="Đang tải" />}
      {tokens.isError && <p role="alert" className="text-sm text-err">{(tokens.error as Error).message}</p>}
      {tokens.data?.length === 0 && <p className="text-sm text-pencil">Chưa có mã nào.</p>}
      {!!tokens.data?.length && (
        <ul className="divide-y divide-rule border-t border-rule">
          {tokens.data.map((t) => (
            <li key={t.id} className="flex items-center gap-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{t.label} <span className="ml-1 text-xs font-normal text-pencil">{t.role === "admin" ? "quản trị" : "người dùng"}</span></div>
                <div className="text-xs text-pencil">Tạo {relTime(t.created_at)} · {t.last_used_at ? `dùng ${relTime(t.last_used_at)}` : "chưa dùng"}</div>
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


/* ---------- print policy ---------- */

type PForm = {
  force_monochrome: boolean; default_duplex: Duplex | ""; max_copies: string; max_pages_per_job: string; approval_over_pages: string;
  hours_on: boolean; start: string; end: string; guest_daily_page_limit: string; allow_scan: boolean; guest_allow_scan: boolean;
};
const toForm = (p: Policy): PForm => ({
  force_monochrome: p.force_monochrome, default_duplex: p.default_duplex ?? "", max_copies: String(p.max_copies),
  max_pages_per_job: p.max_pages_per_job != null ? String(p.max_pages_per_job) : "", approval_over_pages: p.approval_over_pages != null ? String(p.approval_over_pages) : "",
  hours_on: !!p.allowed_hours, start: p.allowed_hours?.start ?? "07:00", end: p.allowed_hours?.end ?? "22:00",
  guest_daily_page_limit: p.guest_daily_page_limit != null ? String(p.guest_daily_page_limit) : "",
  allow_scan: p.allow_scan ?? false, guest_allow_scan: p.guest_allow_scan ?? false,
});
const intOrNull = (v: string) => (v.trim() === "" ? null : Number(v));
const badInt = (n: number | null, min: number, max: number) => n !== null && (!Number.isInteger(n) || n < min || n > max);

function validate(f: PForm): Record<string, string> {
  const e: Record<string, string> = {};
  const mc = Number(f.max_copies);
  if (f.max_copies.trim() === "" || badInt(mc, 1, 99)) e.max_copies = "Nhập số từ 1 đến 99.";
  const mp = intOrNull(f.max_pages_per_job), ap = intOrNull(f.approval_over_pages), gl = intOrNull(f.guest_daily_page_limit);
  if (badInt(mp, 1, 10000)) e.max_pages_per_job = "Nhập số từ 1 đến 10000, hoặc để trống.";
  if (badInt(ap, 1, 10000)) e.approval_over_pages = "Nhập số từ 1 đến 10000, hoặc để trống.";
  if (badInt(gl, 1, 10000)) e.guest_daily_page_limit = "Nhập số từ 1 đến 10000, hoặc để trống.";
  if (!e.max_pages_per_job && !e.approval_over_pages && mp !== null && ap !== null && ap >= mp) e.approval_over_pages = "Ngưỡng duyệt phải nhỏ hơn số trang tối đa, nếu không lệnh sẽ bị chặn trước khi tới bước duyệt.";
  if (f.hours_on && (!f.start || !f.end)) e.hours = "Chọn giờ bắt đầu và kết thúc.";
  else if (f.hours_on && f.start === f.end) e.hours = "Giờ bắt đầu và kết thúc không được trùng nhau.";
  return e;
}

function NumField({ id, label, value, onChange, error, hint, placeholder, width = "max-w-[160px]" }: {
  id: string; label: string; value: string; onChange: (v: string) => void; error?: string; hint?: string; placeholder?: string; width?: string;
}) {
  return (
    <div>
      <label htmlFor={id} className="label">{label}</label>
      <input id={id} className={cn("input", width, error && "!border-err")} inputMode="numeric" value={value} placeholder={placeholder}
        onChange={(e) => onChange(e.target.value.replace(/\D/g, ""))} aria-invalid={!!error} aria-describedby={`${id}-d`} />
      <p id={`${id}-d`} role={error ? "alert" : undefined} className={cn("mt-1 text-xs", error ? "text-err" : "text-pencil")}>{error ?? hint}</p>
    </div>
  );
}

function PolicySection() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["policy"], queryFn: api.policy });
  const [f, setF] = useState<PForm | null>(null);
  const base = q.data ? toForm(q.data) : null;
  const cur = f ?? base;
  const save = useMutation({
    mutationFn: (p: Policy) => api.setPolicy(p),
    onSuccess: () => { toast.success("Đã lưu chính sách in"); setF(null); qc.invalidateQueries({ queryKey: ["policy"] }); qc.invalidateQueries({ queryKey: ["me"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  if (q.isLoading || !cur || !base) return q.isError ? <p role="alert" className="text-sm text-err">{(q.error as Error).message}</p> : <Spinner className="h-5 w-5 text-pencil" />;
  const errs = validate(cur);
  const dirty = JSON.stringify(cur) !== JSON.stringify(base);
  const set = (p: Partial<PForm>) => setF({ ...cur, ...p });
  const submit = () => {
    if (Object.keys(errs).length) return;
    save.mutate({
      force_monochrome: cur.force_monochrome, default_duplex: cur.default_duplex || null, max_copies: Number(cur.max_copies),
      max_pages_per_job: intOrNull(cur.max_pages_per_job), approval_over_pages: intOrNull(cur.approval_over_pages),
      allowed_hours: cur.hours_on ? { start: cur.start, end: cur.end, tz: q.data!.allowed_hours?.tz ?? "Asia/Ho_Chi_Minh" } : null,
      guest_daily_page_limit: intOrNull(cur.guest_daily_page_limit),
      allow_scan: cur.allow_scan, guest_allow_scan: cur.guest_allow_scan,
    });
  };
  return (
    <form className="card divide-y divide-rule" onSubmit={(e) => { e.preventDefault(); submit(); }} aria-labelledby="h-policy">
      <div className="space-y-1 p-5">
        <h2 id="h-policy" className="text-lg">Chính sách in</h2>
        <p className="text-sm text-pencil">Áp dụng cho người dùng và khách. Quản trị viên không bị giới hạn.</p>
      </div>
      <div className="flex items-center justify-between gap-3 px-5 py-3">
        <div><div className="font-medium">Cho người dùng quét tài liệu</div><div className="text-xs text-pencil">Người vào bằng link mời có thể quét từ máy in đa năng. Người được cho phép có thể quét bất cứ thứ gì đang nằm trên mặt kính/khay của máy quét ở nhà.</div></div>
        <Switch checked={cur.allow_scan} onChange={(v) => set({ allow_scan: v })} label="Cho người dùng quét tài liệu" />
      </div>
      <div className="flex items-center justify-between gap-3 px-5 py-3">
        <div><div className="font-medium">Cho khách quét tài liệu</div><div className="text-xs text-pencil">Người vào bằng mật khẩu chung. Mặc định tắt.</div></div>
        <Switch checked={cur.guest_allow_scan} onChange={(v) => set({ guest_allow_scan: v })} label="Cho khách quét tài liệu" />
      </div>
      <div className="flex items-center justify-between gap-3 px-5 py-3">
        <div><div className="font-medium">Chỉ in đen trắng</div><div className="text-xs text-pencil">Mọi lệnh in được đổi sang đen trắng để tiết kiệm mực.</div></div>
        <Switch checked={cur.force_monochrome} onChange={(v) => set({ force_monochrome: v })} label="Chỉ in đen trắng" />
      </div>
      <div className="space-y-2 px-5 py-4">
        <div className="label !mb-0">In hai mặt mặc định</div>
        <Seg<Duplex | ""> label="In hai mặt mặc định" value={cur.default_duplex} onChange={(v) => set({ default_duplex: v })}
          options={[{ v: "", label: "Theo máy in" }, { v: "one-sided", label: "Một mặt" }, { v: "two-sided-long-edge", label: "2 mặt dài" }, { v: "two-sided-short-edge", label: "2 mặt ngắn" }]} />
      </div>
      <div className="grid gap-4 px-5 py-4 sm:grid-cols-2">
        <NumField id="p-copies" label="Số bản tối đa mỗi lệnh" value={cur.max_copies} onChange={(v) => set({ max_copies: v })} error={errs.max_copies} hint="Từ 1 đến 99." />
        <NumField id="p-maxp" label="Số trang tối đa mỗi lệnh" value={cur.max_pages_per_job} onChange={(v) => set({ max_pages_per_job: v })} error={errs.max_pages_per_job} placeholder="Không giới hạn" hint="Lệnh vượt mức này bị từ chối." />
        <NumField id="p-appr" label="Cần duyệt khi vượt (trang)" value={cur.approval_over_pages} onChange={(v) => set({ approval_over_pages: v })} error={errs.approval_over_pages} placeholder="Không cần duyệt" hint="Lệnh lớn hơn sẽ chờ bạn đồng ý." />
        <NumField id="p-guest" label="Hạn mức khách mỗi ngày (trang)" value={cur.guest_daily_page_limit} onChange={(v) => set({ guest_daily_page_limit: v })} error={errs.guest_daily_page_limit} placeholder="Không giới hạn" hint="Cho người vào bằng mật khẩu chung." />
      </div>
      <div className="space-y-3 px-5 py-4">
        <div className="flex items-center justify-between gap-3">
          <div><div className="font-medium">Chỉ cho in trong khung giờ</div><div className="text-xs text-pencil">Giờ Việt Nam (Asia/Ho_Chi_Minh).</div></div>
          <Switch checked={cur.hours_on} onChange={(v) => set({ hours_on: v })} label="Giới hạn giờ in" />
        </div>
        {cur.hours_on && (
          <div className="flex flex-wrap items-end gap-3">
            <div><label htmlFor="p-start" className="label">Từ</label><input id="p-start" type="time" className="input !w-[130px]" value={cur.start} onChange={(e) => set({ start: e.target.value })} /></div>
            <div><label htmlFor="p-end" className="label">Đến</label><input id="p-end" type="time" className="input !w-[130px]" value={cur.end} onChange={(e) => set({ end: e.target.value })} /></div>
            {errs.hours && <p role="alert" className="w-full text-xs text-err">{errs.hours}</p>}
          </div>
        )}
      </div>
      <div className="flex items-center gap-2 px-5 py-4">
        <button className="btn-primary" disabled={!dirty || Object.keys(errs).length > 0 || save.isPending}>{save.isPending && <Spinner />} Lưu chính sách</button>
        {dirty && <button type="button" className="btn-quiet" onClick={() => setF(null)}>Hoàn tác</button>}
      </div>
    </form>
  );
}

/* ---------- telegram ---------- */

function TelegramSection() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["telegram"], queryFn: api.telegram });
  const [token, setToken] = useState("");
  const [chat, setChat] = useState<string | null>(null);
  const chatVal = chat ?? q.data?.chat_id ?? "";
  const chatBad = chatVal.trim() !== "" && !/^-?\d+$|^@[A-Za-z0-9_]{4,}$/.test(chatVal.trim());
  const tokenBad = token.trim() !== "" && !/^\d{6,}:[A-Za-z0-9_-]{20,}$/.test(token.trim());
  const dirty = token.trim() !== "" || (chat !== null && chat.trim() !== (q.data?.chat_id ?? ""));
  const done = (m: string) => { toast.success(m); setToken(""); setChat(null); qc.invalidateQueries({ queryKey: ["telegram"] }); qc.invalidateQueries({ queryKey: ["setup"] }); };
  const save = useMutation({
    mutationFn: () => api.setTelegram({ ...(token.trim() ? { bot_token: token.trim() } : {}), chat_id: chatVal.trim() }),
    onSuccess: () => done("Đã lưu cấu hình Telegram"),
    onError: (e: Error) => toast.error(e.message),
  });
  const clear = useMutation({
    mutationFn: () => api.setTelegram({ bot_token: "", chat_id: "" }),
    onSuccess: () => done("Đã tắt thông báo Telegram"),
    onError: (e: Error) => toast.error(e.message),
  });
  const test = useMutation({
    mutationFn: api.testTelegram,
    onSuccess: () => toast.success("Đã gửi tin thử. Kiểm tra Telegram của bạn"),
    onError: (e: Error) => toast.error(e.message),
  });
  if (q.isLoading) return <Spinner className="h-5 w-5 text-pencil" />;
  const cfg = q.data;
  return (
    <section className="card space-y-4 p-5" aria-labelledby="h-tg">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="h-tg" className="text-lg">Thông báo Telegram</h2>
        <span className={cn("badge", cfg?.configured ? "tone-ok" : "tone-mute")}>{cfg?.configured ? "Đã cấu hình" : "Chưa cấu hình"}</span>
      </div>
      <p className="text-sm text-pencil">Nhận tin khi lệnh in lỗi, có lệnh chờ duyệt, máy in báo lỗi hoặc hết giấy, máy tính ở nhà mất kết nối, có yêu cầu ghép nối mới.</p>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (!chatBad && !tokenBad && dirty) save.mutate(); }}>
        <Field label="Bot token" hint={tokenBad ? undefined : cfg?.configured ? `Đã lưu (${cfg.bot_token_hint}). Để trống để giữ nguyên, nhập mới để thay.` : "Lấy từ @BotFather, xem hướng dẫn bên dưới."}>
          <input className={cn("input font-mono", tokenBad && "!border-err")} type="password" autoComplete="off" spellCheck={false} value={token} onChange={(e) => setToken(e.target.value)}
            placeholder={cfg?.configured ? "Giữ nguyên token đã lưu" : "123456789:AA..."} aria-label="Bot token" aria-invalid={tokenBad} />
          {tokenBad && <p role="alert" className="mt-1 text-xs text-err">Token có dạng 123456789:AAxxxxxxxx. Kiểm tra lại đã sao chép đủ chưa.</p>}
        </Field>
        <Field label="Chat ID" hint={chatBad ? undefined : "Số nhận tin, ví dụ 123456789 (nhóm thường bắt đầu bằng dấu trừ)."}>
          <input className={cn("input max-w-[260px]", chatBad && "!border-err")} inputMode="text" autoComplete="off" value={chatVal} onChange={(e) => setChat(e.target.value)} placeholder="123456789" aria-label="Chat ID" aria-invalid={chatBad} />
          {chatBad && <p role="alert" className="mt-1 text-xs text-err">Chat ID chỉ gồm số (có thể có dấu trừ phía trước).</p>}
        </Field>
        <div className="flex flex-wrap gap-2 pt-1">
          <button className="btn-primary" disabled={!dirty || chatBad || tokenBad || save.isPending}>{save.isPending && <Spinner />} Lưu</button>
          <button type="button" className="btn-ghost" disabled={!cfg?.configured || dirty || test.isPending} onClick={() => test.mutate()}>{test.isPending && <Spinner />} Gửi thử</button>
          {cfg?.configured && <button type="button" className="btn-danger" disabled={clear.isPending} onClick={() => { if (confirm("Tắt thông báo Telegram và xóa token đã lưu?")) clear.mutate(); }}>Xóa cấu hình</button>}
        </div>
        {dirty && cfg?.configured && <p className="text-xs text-pencil">Lưu thay đổi trước khi gửi thử.</p>}
      </form>
      <details className="rounded border border-rule p-3 text-sm">
        <summary className="cursor-pointer font-medium">Cách lấy bot token và chat ID</summary>
        <ol className="mt-2 list-decimal space-y-1 pl-5 text-pencil">
          <li>Mở Telegram, nhắn cho <strong className="text-graphite">@BotFather</strong>, gửi <code>/newbot</code> và đặt tên. BotFather trả về bot token.</li>
          <li>Mở bot vừa tạo và bấm Start (hoặc thêm bot vào nhóm cần nhận tin).</li>
          <li>Để lấy chat ID, nhắn cho <strong className="text-graphite">@userinfobot</strong>. Số hiện ra là chat ID của bạn.</li>
          <li>Dán cả hai vào đây, bấm Lưu rồi Gửi thử.</li>
        </ol>
      </details>
    </section>
  );
}

/* ---------- other sections ---------- */

function GuestLinkSection() {
  return (
    <section className="card space-y-3 p-5" aria-labelledby="h-guest-link">
      <h2 id="h-guest-link" className="text-lg">Truy cập khách (mật khẩu chung)</h2>
      <p className="text-sm text-pencil">Mật khẩu chung, link trang in và phiên khách nay nằm ở trang Người dùng, cạnh link mời. Link mời cho biết ai in gì và cho đặt hạn mức riêng nên nên dùng trước.</p>
      <button className="btn-ghost" onClick={() => go("people")}>Mở trang Người dùng <ChevronRight className="h-4 w-4" aria-hidden strokeWidth={1.75} /></button>
    </section>
  );
}

function AdminAccessSection() {
  const q = useQuery({ queryKey: ["settings"], queryFn: api.settings, refetchInterval: 15000 });
  const s = q.data;
  if (q.isLoading) return <Spinner className="h-5 w-5 text-pencil" />;
  if (!s) return <p role="alert" className="text-sm text-err">{(q.error as Error | null)?.message}</p>;
  return (
    <section className="card space-y-3 p-5" aria-labelledby="h-admin">
      <h2 id="h-admin" className="text-lg">Truy cập quản trị</h2>
      <p className="text-sm text-pencil">Trang quản trị chỉ mở được từ máy chủ này hoặc từ thiết bị cùng mạng Tailscale. Người ngoài mở link công khai chỉ thấy trang in.</p>
      {s.admin_urls.length > 0 ? (
        <ul className="space-y-2">{s.admin_urls.map((u) => <li key={u}><CopyRow value={u} what="địa chỉ" /></li>)}</ul>
      ) : (
        <p role="status" className="text-sm text-warn-text">Chưa có địa chỉ quản trị nào đang hoạt động.</p>
      )}
      <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto,1fr]">
        <dt className="text-pencil">Tailscale</dt>
        <dd>{s.tailscale.detected ? "Đã phát hiện" : "Chưa phát hiện"}</dd>
        {s.tailscale.ips.length > 0 && (<><dt className="text-pencil">IP</dt><dd className="break-all font-mono">{s.tailscale.ips.join(", ")}</dd></>)}
        {s.tailscale.dns_name && (<><dt className="text-pencil">Tên máy</dt><dd className="break-all font-mono">{s.tailscale.dns_name}</dd></>)}
        <dt className="text-pencil">Cổng quản trị</dt>
        <dd>{s.admin_port ? s.admin_port : "Tắt"}</dd>
      </dl>
      <p role="note" className="flex items-start gap-2 rounded bg-warn-soft p-3 text-sm text-warn-text">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
        Không mở cổng quản trị{s.admin_port ? ` ${s.admin_port}` : " (mặc định 8081)"} ra Internet và không đặt reverse proxy trỏ vào cổng này.
      </p>
    </section>
  );
}

const SECTIONS = [
  { id: "policy", label: "Chính sách in", sub: "Đen trắng, số bản, giờ in, duyệt lệnh lớn", el: () => <PolicySection /> },
  { id: "telegram", label: "Thông báo Telegram", sub: "Tin khi lỗi hoặc có lệnh chờ duyệt", el: () => <TelegramSection /> },
  { id: "push", label: "Thông báo trên thiết bị", sub: "Lệnh chờ duyệt, máy in lỗi", el: () => <PushToggle what="lệnh chờ duyệt, máy in lỗi hoặc ngoại tuyến" /> },
  { id: "guest", label: "Truy cập khách", sub: "Mật khẩu chung nằm ở trang Người dùng", el: () => <GuestLinkSection /> },
  { id: "iphone", label: "iPhone", sub: "Phím tắt và mã cá nhân", el: () => <div className="space-y-6"><ShortcutSection /><TokensSection /></div> },
  { id: "agent-update", label: "Cập nhật agent", sub: "Tự cập nhật máy tính ở nhà", el: () => <AgentUpdateToggle /> },
  { id: "audit", label: "Nhật ký", sub: "Ai đã làm gì trên trang quản trị", el: () => <AuditLog /> },
  { id: "backup", label: "Sao lưu & khôi phục", sub: "Tải cấu hình về hoặc khôi phục", el: () => <BackupRestore /> },
  { id: "admin", label: "Truy cập quản trị", sub: "Địa chỉ và mạng được phép", el: () => <AdminAccessSection /> },
] as const;

export default function SettingsPage() {
  const params = useHashParams();
  const sid = params.get("s");
  const active = SECTIONS.find((s) => s.id === sid) ?? null;
  const shown = active ?? SECTIONS[0];
  return (
    <div className="mx-auto max-w-5xl">
      <h1 className={cn("mb-4 text-xl", active && "max-md:hidden")}>Cài đặt</h1>
      <div className="md:grid md:grid-cols-[220px,1fr] md:gap-8">
        <nav aria-label="Mục cài đặt" className={cn(active && "max-md:hidden")}>
          <ul className="card divide-y divide-rule md:divide-y-0 md:border-0 md:bg-transparent md:space-y-1">
            {SECTIONS.map((s) => {
              const on = shown.id === s.id;
              return (
                <li key={s.id}>
                  <button onClick={() => go("settings", { s: s.id })} aria-current={on ? "page" : undefined}
                    className={cn("flex min-h-[52px] w-full items-center justify-between gap-2 px-4 py-2 text-left md:rounded", on ? "md:bg-sunken md:font-medium" : "md:hover:bg-sunken")}>
                    <span className="min-w-0">
                      <span className="block">{s.label}</span>
                      <span className="block truncate text-xs font-normal text-pencil md:hidden">{s.sub}</span>
                    </span>
                    <ChevronRight className="h-5 w-5 shrink-0 text-pencil md:hidden" aria-hidden strokeWidth={1.75} />
                  </button>
                </li>
              );
            })}
          </ul>
        </nav>
        <div className={cn("min-w-0", !active && "max-md:hidden")}>
          {active && (
            <button className="btn-quiet btn-sm mb-3 !px-1 text-pencil md:hidden" onClick={() => go("settings")}>
              <ChevronLeft className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Cài đặt
            </button>
          )}
          {shown.el()}
        </div>
      </div>
    </div>
  );
}
