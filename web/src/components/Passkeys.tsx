import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Fingerprint, KeyRound, Pencil, Trash2, X } from "lucide-react";
import { api } from "../api";
import type { PasskeyInfo } from "../types";
import { Sheet, Spinner } from "./ui";
import { clearLocalPasskey, dismissNudge, hasLocalPasskey, nudgeDismissed, passkeyErrorText, registerPasskey } from "../passkey";
import { relTime } from "../util";

export function PasskeyRow({ k, onDelete, busy, onRename }: { k: PasskeyInfo; onDelete: () => void; busy?: boolean; onRename?: () => void }) {
  return (
    <li className="flex items-center gap-2 py-3">
      <KeyRound className="h-5 w-5 shrink-0 text-pencil" aria-hidden strokeWidth={1.75} />
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium">{k.label || "Passkey"}</div>
        <div className="text-xs text-pencil">
          Tạo {relTime(k.created_at).toLowerCase()} · {k.last_used_at ? `dùng ${relTime(k.last_used_at).toLowerCase()}` : "chưa dùng"}
        </div>
      </div>
      {onRename && (
        <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-pencil" onClick={onRename} aria-label={`Đổi tên ${k.label}`}>
          <Pencil className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
        </button>
      )}
      <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-err" disabled={busy} onClick={onDelete} aria-label={`Xóa ${k.label}`}>
        <Trash2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
      </button>
    </li>
  );
}

/** "Passkey của tôi": list, rename, delete and add a passkey (print site, signed in). */
export function PasskeysSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["passkeys"], queryFn: api.myPasskeys, enabled: open });
  const [editing, setEditing] = useState<{ id: string; label: string } | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["passkeys"] });

  const add = useMutation({
    mutationFn: registerPasskey,
    onSuccess: () => { toast.success("Đã lưu passkey. Lần sau đăng nhập bằng Face ID / vân tay."); refresh(); },
    onError: (e) => { const m = passkeyErrorText(e); if (m) toast.error(m); },
  });
  const del = useMutation({
    mutationFn: api.deleteMyPasskey,
    onSuccess: () => {
      toast.success("Đã xóa passkey");
      refresh();
      api.myPasskeys().then((l) => { if (l.length === 0) clearLocalPasskey(); }).catch(() => {});
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const rename = useMutation({
    mutationFn: (v: { id: string; label: string }) => api.renamePasskey(v.id, v.label),
    onSuccess: () => { setEditing(null); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <Sheet open={open} onClose={onClose} title="Passkey của tôi"
      footer={<div className="flex gap-2"><button className="btn-ghost" onClick={onClose}>Đóng</button>
        <button className="btn-primary flex-1" onClick={() => add.mutate()} disabled={add.isPending}>
          {add.isPending ? <Spinner /> : <Fingerprint className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />} Thêm passkey cho thiết bị này
        </button></div>}>
      <p className="mb-3 text-sm text-pencil">Passkey cho phép đăng nhập bằng Face ID, Touch ID hoặc vân tay, không cần nhớ mật khẩu. Xóa passkey ở đây là thiết bị đó không đăng nhập bằng passkey được nữa.</p>
      {list.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
      {list.isError && <p role="alert" className="text-sm text-err">{(list.error as Error).message}</p>}
      {list.data && list.data.length === 0 && <p className="text-sm text-pencil">Chưa có passkey nào.</p>}
      {list.data && list.data.length > 0 && (
        <ul className="divide-y divide-rule">
          {list.data.map((k) => editing?.id === k.id ? (
            <li key={k.id} className="py-3">
              <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (editing.label.trim()) rename.mutate(editing); }}>
                <input className="input !text-base" value={editing.label} maxLength={60} autoFocus aria-label="Tên passkey"
                  onChange={(e) => setEditing({ id: k.id, label: e.target.value })} />
                <button className="btn-primary" disabled={rename.isPending || !editing.label.trim()}>Lưu</button>
                <button type="button" className="btn-quiet !min-w-[44px] !px-0" onClick={() => setEditing(null)} aria-label="Hủy"><X className="h-[18px] w-[18px]" aria-hidden /></button>
              </form>
            </li>
          ) : (
            <PasskeyRow key={k.id} k={k} busy={del.isPending && del.variables === k.id} onRename={() => setEditing({ id: k.id, label: k.label })}
              onDelete={() => { if (confirm(`Xóa passkey "${k.label}"?`)) del.mutate(k.id); }} />
          ))}
        </ul>
      )}
    </Sheet>
  );
}

/** One-time, dismissible prompt for a signed-in device that has no passkey yet. */
export function PasskeyNudge({ onManage }: { onManage: () => void }) {
  const [gone, setGone] = useState(() => hasLocalPasskey() || nudgeDismissed());
  const qc = useQueryClient();
  const add = useMutation({
    mutationFn: registerPasskey,
    onSuccess: () => { toast.success("Đã lưu passkey. Lần sau đăng nhập bằng Face ID / vân tay."); qc.invalidateQueries({ queryKey: ["passkeys"] }); setGone(true); },
    onError: (e) => { const m = passkeyErrorText(e); if (m) toast.error(m); },
  });
  if (gone) return null;
  const close = () => { dismissNudge(); setGone(true); };
  return (
    <div role="region" aria-label="Lưu passkey" className="flex items-start gap-3 border-b border-rule bg-sunken px-4 py-3 text-sm">
      <Fingerprint className="mt-0.5 h-5 w-5 shrink-0" aria-hidden strokeWidth={1.75} />
      <div className="min-w-0 flex-1 space-y-2">
        <p>Lưu passkey để lần sau đăng nhập bằng Face ID.</p>
        <div className="flex flex-wrap gap-2">
          <button className="btn-primary btn-sm" onClick={() => add.mutate()} disabled={add.isPending}>{add.isPending && <Spinner />} Lưu passkey</button>
          <button className="btn-quiet btn-sm" onClick={() => { close(); onManage(); }}>Xem passkey</button>
        </div>
      </div>
      <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 -my-2 -mr-2 text-pencil" onClick={close} aria-label="Để sau"><X className="h-5 w-5" aria-hidden /></button>
    </div>
  );
}

/** Admin: passkeys of one person, with delete. */
export function PersonPasskeys({ pid, name }: { pid: string; name: string }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["person-passkeys", pid], queryFn: () => api.personPasskeys(pid) });
  const del = useMutation({
    mutationFn: (id: string) => api.deletePersonPasskey(pid, id),
    onSuccess: () => { toast.success("Đã xóa passkey"); qc.invalidateQueries({ queryKey: ["person-passkeys", pid] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  if (!list.data || list.data.length === 0) return <p className="text-xs text-pencil">{name} chưa có passkey nào.</p>;
  return (
    <div>
      <h3 className="text-sm font-medium">Passkey của {name}</h3>
      <ul className="divide-y divide-rule">
        {list.data.map((k) => <PasskeyRow key={k.id} k={k} busy={del.isPending && del.variables === k.id}
          onDelete={() => { if (confirm(`Xóa passkey "${k.label}" của ${name}?`)) del.mutate(k.id); }} />)}
      </ul>
    </div>
  );
}

/** Admin: passkeys made by people signed in with the shared password. */
export function GuestPasskeys() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["guest-passkeys"], queryFn: api.guestPasskeys });
  const del = useMutation({
    mutationFn: api.deleteGuestPasskey,
    onSuccess: () => { toast.success("Đã xóa passkey"); qc.invalidateQueries({ queryKey: ["guest-passkeys"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <section aria-labelledby="h-guest-pk" className="space-y-2">
      <h2 id="h-guest-pk" className="text-lg">Passkey của khách dùng mật khẩu chung</h2>
      {q.data && !q.data.available && <p className="text-sm text-pencil">Passkey chưa bật: cần đặt PUBLIC_URL dạng https://tên-miền (không phải địa chỉ IP).</p>}
      {q.data?.available && q.data.guests.length === 0 && <p className="text-sm text-pencil">Chưa có khách nào lưu passkey. Đổi hoặc tắt mật khẩu chia sẻ sẽ xóa hết các passkey này.</p>}
      {q.data && q.data.guests.length > 0 && (
        <ul className="card divide-y divide-rule px-4">
          {q.data.guests.map((k) => <PasskeyRow key={k.id} k={k} busy={del.isPending && del.variables === k.id}
            onDelete={() => { if (confirm(`Xóa passkey "${k.label}"?`)) del.mutate(k.id); }} />)}
        </ul>
      )}
    </section>
  );
}
