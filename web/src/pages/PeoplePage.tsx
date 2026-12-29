import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, Link2, Share2, UserPlus } from "lucide-react";
import { api } from "../api";
import type { CreatedInvite, Person } from "../types";
import { Empty, Field, PageTitle, Seg, Sheet, Spinner, Switch } from "../components/ui";
import QrCode from "../components/QrCode";
import GuestAccess, { copy } from "../components/GuestAccess";
import { GuestPasskeys, PersonPasskeys } from "../components/Passkeys";
import { cn, nf, relTime } from "../util";

/* ---------- create / edit person ---------- */

function PersonSheet({ person, onClose, onInvite }: { person: Person | "new" | null; onClose: () => void; onInvite: (p: Person) => void }) {
  const qc = useQueryClient();
  const isNew = person === "new";
  const p = person && person !== "new" ? person : null;
  const [name, setName] = useState(p?.name ?? "");
  const [limit, setLimit] = useState(p?.daily_page_limit != null ? String(p.daily_page_limit) : "");
  const limitNum = limit.trim() === "" ? null : Number(limit);
  const limitBad = limitNum !== null && (!Number.isInteger(limitNum) || limitNum < 1 || limitNum > 10000);
  const nameBad = name.trim().length === 0 || name.trim().length > 60;
  const refresh = () => { qc.invalidateQueries({ queryKey: ["people"] }); qc.invalidateQueries({ queryKey: ["dashboard"] }); };

  const save = useMutation({
    mutationFn: async () => {
      if (isNew) {
        const created = await api.createPerson(name.trim());
        if (limitNum !== null) await api.patchPerson(created.id, { daily_page_limit: limitNum });
        return;
      }
      await api.patchPerson(p!.id, { name: name.trim(), daily_page_limit: limitNum });
    },
    onSuccess: () => { toast.success(isNew ? "Đã thêm người dùng" : "Đã lưu"); refresh(); onClose(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const revoke = useMutation({
    mutationFn: () => api.revokePersonSessions(p!.id),
    onSuccess: () => { toast.success(`Đã thu hồi phiên và mã của ${p!.name}`); },
    onError: (e: Error) => toast.error(e.message),
  });
  const unTg = useMutation({
    mutationFn: () => api.adminTelegramUnlink(p!.id),
    onSuccess: () => { toast.success(`Đã gỡ Telegram của ${p!.name}`); refresh(); onClose(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const del = useMutation({
    mutationFn: () => api.deletePerson(p!.id),
    onSuccess: () => { toast.success("Đã xóa người dùng"); refresh(); onClose(); },
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <Sheet open={!!person} onClose={onClose} title={isNew ? "Thêm người dùng" : "Sửa người dùng"}
      footer={<div className="flex gap-2"><button className="btn-ghost" onClick={onClose}>Đóng</button>
        <button form="person-form" className="btn-primary flex-1" disabled={nameBad || limitBad || save.isPending}>{save.isPending && <Spinner />} Lưu</button></div>}>
      <form id="person-form" className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (!nameBad && !limitBad) save.mutate(); }}>
        <Field label="Tên hiển thị">
          <input className="input" value={name} maxLength={60} autoFocus={isNew} onChange={(e) => setName(e.target.value)} placeholder="Ví dụ: Lan" aria-label="Tên hiển thị" />
        </Field>
        <Field label="Hạn mức trang mỗi ngày" hint={limitBad ? undefined : "Để trống nếu không giới hạn."}>
          <input className={cn("input", limitBad && "!border-err")} inputMode="numeric" value={limit} onChange={(e) => setLimit(e.target.value.replace(/\D/g, ""))} placeholder="Không giới hạn" aria-label="Hạn mức trang mỗi ngày" aria-invalid={limitBad} />
          {limitBad && <p role="alert" className="mt-1 text-xs text-err">Nhập số nguyên từ 1 đến 10000, hoặc để trống.</p>}
        </Field>
      </form>
      {p && (
        <div className="mt-6 space-y-2 border-t border-rule pt-4">
          <PersonPasskeys pid={p.id} name={p.name} />
          <button className="btn-ghost w-full" onClick={() => onInvite(p)}><Link2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Tạo link mời cho {p.name}</button>
          {p.telegram && (
            <button className="btn-ghost w-full" disabled={unTg.isPending}
              onClick={() => { if (confirm(`Gỡ kết nối Telegram của ${p.name}?`)) unTg.mutate(); }}>Gỡ kết nối Telegram</button>
          )}
          <button className="btn-ghost w-full" disabled={revoke.isPending}
            onClick={() => { if (confirm(`Đăng xuất ${p.name} khỏi mọi thiết bị? Họ cần link mời mới để vào lại.`)) revoke.mutate(); }}>
            Thu hồi phiên và mã trên mọi thiết bị
          </button>
          <button className="btn-danger w-full" disabled={del.isPending}
            onClick={() => { if (confirm(`Xóa ${p.name}? Lịch sử in vẫn được giữ với tên này.`)) del.mutate(); }}>
            Xóa người dùng
          </button>
        </div>
      )}
    </Sheet>
  );
}

/* ---------- create invite ---------- */

const EXPIRY = [{ v: 24, label: "1 ngày" }, { v: 72, label: "3 ngày" }, { v: 168, label: "7 ngày" }, { v: 720, label: "30 ngày" }];

function InviteSheet({ open, onClose, people, preset }: { open: boolean; onClose: () => void; people: Person[]; preset: Person | null }) {
  const qc = useQueryClient();
  const [mode, setMode] = useState<"new" | "existing">(preset ? "existing" : "new");
  const [name, setName] = useState("");
  const [personId, setPersonId] = useState(preset?.id ?? people[0]?.id ?? "");
  const [maxUses, setMaxUses] = useState("1");
  const [hours, setHours] = useState(72);
  const [made, setMade] = useState<CreatedInvite | null>(null);

  const existing = people.find((x) => x.id === personId);
  const label = mode === "existing" ? existing?.name ?? "" : name.trim();
  const usesNum = Number(maxUses);
  const usesBad = !Number.isInteger(usesNum) || usesNum < 1 || usesNum > 50;
  const invalid = !label || label.length > 60 || usesBad;

  const create = useMutation({
    mutationFn: () => api.createInvite({ name: label, person_id: mode === "existing" ? personId : undefined, max_uses: usesNum, expires_hours: hours }),
    onSuccess: (r) => { setMade(r); qc.invalidateQueries({ queryKey: ["invites"] }); qc.invalidateQueries({ queryKey: ["people"] }); },
    onError: (e: Error) => toast.error(e.message),
  });

  const canShare = typeof navigator !== "undefined" && typeof navigator.share === "function";
  const share = async () => {
    if (!made) return;
    try { await navigator.share({ title: "Link in", text: `Mở link này để in qua máy in nhà mình:`, url: made.url }); }
    catch (e) { if ((e as Error).name !== "AbortError") toast.error("Không mở được bảng chia sẻ"); }
  };

  return (
    <Sheet open={open} onClose={onClose} title={made ? "Link mời đã sẵn sàng" : "Tạo link mời"}
      footer={made
        ? <button className="btn-primary w-full" onClick={onClose}>Xong</button>
        : <div className="flex gap-2"><button className="btn-ghost" onClick={onClose}>Hủy</button>
            <button form="invite-form" className="btn-primary flex-1" disabled={invalid || create.isPending}>{create.isPending && <Spinner />} Tạo link</button></div>}>
      {made ? (
        <div className="space-y-4">
          <p className="rounded bg-warn-soft p-3 text-sm text-warn-text">Link này chỉ hiện một lần. Hãy gửi cho {made.invite.name} ngay bây giờ.</p>
          <div className="flex justify-center"><QrCode value={made.url} /></div>
          <p className="text-center text-xs text-pencil">Quét mã bằng camera điện thoại để mở link.</p>
          <code className="block break-all rounded bg-sunken px-3 py-2 text-xs">{made.url}</code>
          <div className="flex gap-2">
            <button className="btn-ghost flex-1" onClick={() => copy(made.url, "link mời")}><Copy className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Sao chép</button>
            {canShare && <button className="btn-primary flex-1" onClick={share}><Share2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Gửi qua Zalo, Messenger</button>}
          </div>
          <p className="text-xs text-pencil">
            Dùng được {made.invite.max_uses} lần{made.invite.expires_at ? `, hết hạn ${relTime(made.invite.expires_at).toLowerCase()}` : ""}.
          </p>
        </div>
      ) : (
        <form id="invite-form" className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (!invalid) create.mutate(); }}>
          {people.length > 0 && (
            <Seg label="Người nhận" value={mode} onChange={setMode} options={[{ v: "new", label: "Người mới" }, { v: "existing", label: "Người đã có" }]} />
          )}
          {mode === "new" ? (
            <Field label="Tên người nhận" hint="Tên này hiện trong lịch sử in. Tạo người dùng mới khi link được mở.">
              <input className="input" autoFocus value={name} maxLength={60} onChange={(e) => setName(e.target.value)} placeholder="Ví dụ: Mẹ" aria-label="Tên người nhận" />
            </Field>
          ) : (
            <Field label="Chọn người" hint="Mở link trên thiết bị mới sẽ thêm thiết bị cho người này.">
              <select className="input" value={personId} onChange={(e) => setPersonId(e.target.value)} aria-label="Chọn người">
                {people.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
              </select>
            </Field>
          )}
          <div className="grid grid-cols-2 gap-3">
            <Field label="Số lần dùng tối đa">
              <input className={cn("input", usesBad && "!border-err")} inputMode="numeric" value={maxUses} onChange={(e) => setMaxUses(e.target.value.replace(/\D/g, ""))} aria-label="Số lần dùng tối đa" aria-invalid={usesBad} />
            </Field>
            <Field label="Hết hạn sau">
              <select className="input" value={hours} onChange={(e) => setHours(Number(e.target.value))} aria-label="Hết hạn sau">
                {EXPIRY.map((x) => <option key={x.v} value={x.v}>{x.label}</option>)}
              </select>
            </Field>
          </div>
          {usesBad && <p role="alert" className="text-xs text-err">Số lần dùng từ 1 đến 50.</p>}
          <p className="text-xs text-pencil">Mỗi thiết bị mở link tính là một lần dùng. Gửi cho một người thì để 1 lần là đủ.</p>
        </form>
      )}
    </Sheet>
  );
}

/* ---------- page ---------- */

export default function PeoplePage() {
  const qc = useQueryClient();
  const people = useQuery({ queryKey: ["people"], queryFn: api.people, refetchInterval: 15000 });
  const invites = useQuery({ queryKey: ["invites"], queryFn: api.invites, refetchInterval: 15000 });
  const [editing, setEditing] = useState<Person | "new" | null>(null);
  const [inviteFor, setInviteFor] = useState<{ preset: Person | null; n: number } | null>(null);

  const toggle = useMutation({
    mutationFn: (v: { id: string; disabled: boolean }) => api.patchPerson(v.id, { disabled: v.disabled }),
    onSuccess: (_r, v) => { toast.success(v.disabled ? "Đã khóa, người này không in được nữa" : "Đã mở lại"); qc.invalidateQueries({ queryKey: ["people"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const revokeInv = useMutation({
    mutationFn: api.revokeInvite,
    onSuccess: () => { toast.success("Đã thu hồi link mời"); qc.invalidateQueries({ queryKey: ["invites"] }); },
    onError: (e: Error) => toast.error(e.message),
  });

  const list = people.data ?? [];
  const activeInvites = (invites.data ?? []).filter((i) => !i.revoked);

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <PageTitle aside={
        <div className="flex gap-2">
          <button className="btn-ghost" onClick={() => setEditing("new")}><UserPlus className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /><span className="max-sm:hidden">Thêm người</span><span className="sm:hidden">Thêm</span></button>
          <button className="btn-primary" onClick={() => setInviteFor({ preset: null, n: Date.now() })}><Link2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /><span className="max-sm:hidden">Tạo link mời</span><span className="sm:hidden">Link mời</span></button>
        </div>
      }>Người dùng</PageTitle>

      <section aria-labelledby="h-people">
        <h2 id="h-people" className="sr-only">Danh sách người dùng</h2>
        {people.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
        {people.isError && <p role="alert" className="text-sm text-err">{(people.error as Error).message}</p>}
        {people.data && list.length === 0 && <Empty title="Chưa có ai">Tạo link mời để gửi cho người thân hoặc đồng nghiệp. Họ mở link là in được, không cần mật khẩu.</Empty>}
        {list.length > 0 && (
          <ul className="card divide-y divide-rule">
            {list.map((p) => (
              <li key={p.id} className="flex items-center gap-1 pl-4 pr-1">
                <button className="min-w-0 flex-1 py-3 text-left" onClick={() => setEditing(p)} aria-label={`Sửa ${p.name}`}>
                  <div className="flex items-baseline gap-2">
                    <span className={cn("truncate font-medium", p.disabled && "text-pencil line-through")}>{p.name}</span>
                    {p.disabled && <span className="badge tone-mute">Đã khóa</span>}
                    {p.telegram && <span className="badge tone-ok">Telegram</span>}
                  </div>
                  <div className="text-xs text-pencil">
                    Hôm nay {nf(p.pages_today)}{p.daily_page_limit != null ? `/${nf(p.daily_page_limit)}` : ""} trang · 30 ngày {nf(p.pages_30d)} trang
                  </div>
                  <div className="text-xs text-pencil">
                    {p.daily_page_limit != null ? `Hạn mức ${nf(p.daily_page_limit)} trang/ngày` : "Không giới hạn"} · {p.last_seen ? `thấy ${relTime(p.last_seen).toLowerCase()}` : "chưa vào lần nào"}
                  </div>
                </button>
                <Switch checked={!p.disabled} label={`Cho phép ${p.name} in`} disabled={toggle.isPending && toggle.variables?.id === p.id}
                  onChange={(on) => toggle.mutate({ id: p.id, disabled: !on })} />
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="h-invites" className="space-y-2">
        <h2 id="h-invites" className="text-lg">Link mời đang dùng được</h2>
        {invites.isLoading && <Spinner className="h-4 w-4 text-pencil" />}
        {invites.data && activeInvites.length === 0 && <p className="text-sm text-pencil">Chưa có link mời nào còn hiệu lực.</p>}
        {activeInvites.length > 0 && (
          <ul className="card divide-y divide-rule">
            {activeInvites.map((i) => (
              <li key={i.id} className="flex items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium">{i.name}</div>
                  <div className="text-xs text-pencil">
                    Đã dùng {i.uses}/{i.max_uses} lần · {i.expires_at ? `hết hạn ${relTime(i.expires_at).toLowerCase()}` : "không hết hạn"}
                  </div>
                </div>
                <button className="btn-danger btn-sm" disabled={revokeInv.isPending && revokeInv.variables === i.id}
                  onClick={() => { if (confirm(`Thu hồi link mời "${i.name}"? Link sẽ không mở được nữa.`)) revokeInv.mutate(i.id); }}>Thu hồi</button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <GuestAccess />

      <GuestPasskeys />

      {editing && <PersonSheet key={editing === "new" ? "new" : editing.id} person={editing} onClose={() => setEditing(null)} onInvite={(p) => { setEditing(null); setInviteFor({ preset: p, n: Date.now() }); }} />}
      {inviteFor && <InviteSheet key={inviteFor.n} open onClose={() => setInviteFor(null)} people={list} preset={inviteFor.preset} />}
    </div>
  );
}
