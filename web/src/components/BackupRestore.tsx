import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import type { RestoreResult } from "../types";
import { Download, Upload } from "lucide-react";
import { api } from "../api";
import { Spinner } from "./ui";

const CONFIRM = "KHÔI PHỤC";
const MAX_BYTES = 2 * 1024 * 1024;

type Parsed = { name: string; data: Record<string, unknown>; people: number; agents: number; invites: number };

export default function BackupRestore() {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [withSecrets, setWithSecrets] = useState(false);
  const [file, setFile] = useState<Parsed | null>(null);
  const [typed, setTyped] = useState("");
  const [err, setErr] = useState("");
  const [preview, setPreview] = useState<RestoreResult | null>(null);
  const [foreignOk, setForeignOk] = useState(false);
  const count = (v: unknown) => (Array.isArray(v) ? v.length : 0);

  const pick = async (f: File | undefined) => {
    setFile(null); setTyped(""); setErr(""); setPreview(null); setForeignOk(false);
    if (!f) return;
    if (f.size > MAX_BYTES) return setErr("File quá lớn (tối đa 2 MB).");
    try {
      const data = JSON.parse(await f.text());
      if (!data || typeof data !== "object" || data.version !== 1) throw new Error();
      setFile({ name: f.name, data, people: count(data.people), agents: count(data.agents), invites: count(data.invites) });
      check.mutate(data);
    } catch {
      setErr("Đây không phải file sao lưu của Print Far Home.");
    }
  };
  const check = useMutation({
    mutationFn: (data: Record<string, unknown>) => api.restoreBackup(data, { dryRun: true }),
    onSuccess: setPreview,
    onError: (e: Error) => { setErr(e.message); setFile(null); },
  });
  const restore = useMutation({
    mutationFn: () => api.restoreBackup(file!.data, { acceptForeign: foreignOk }),
    onSuccess: (r) => {
      toast.success(`Đã khôi phục: ${r.people} người dùng, ${r.agents} máy, ${r.invites} link mời`);
      setFile(null); setTyped(""); setPreview(null); setForeignOk(false); if (input.current) input.current.value = "";
      qc.invalidateQueries();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <section className="card space-y-5 p-5" aria-labelledby="h-backup">
      <h2 id="h-backup" className="text-lg">Sao lưu và khôi phục</h2>
      <div className="space-y-2">
        <p className="text-sm text-pencil">Tải về cấu hình: cài đặt, người dùng, link mời còn hiệu lực, máy đã ghép nối, chính sách, liên kết Telegram. Không gồm file và lịch sử in.</p>
        <label className="flex min-h-[44px] items-center gap-2 text-sm">
          <input type="checkbox" checked={withSecrets} onChange={(e) => setWithSecrets(e.target.checked)} />
          Kèm bí mật: token bot Telegram và mật khẩu chia sẻ (file sẽ chứa bí mật)
        </label>
        {withSecrets && <p role="note" className="rounded bg-warn-soft p-3 text-sm text-warn-text">File sẽ chứa bot token. Cất ở nơi an toàn, đừng gửi cho người khác.</p>}
        <a className="btn-primary inline-flex" href={`/api/backup?secrets=${withSecrets ? 1 : 0}`} download>
          <Download className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Tải bản sao lưu
        </a>
      </div>
      <div className="space-y-3 border-t border-rule pt-4">
        <h3 className="font-medium">Khôi phục từ file</h3>
        <p className="text-sm font-medium">Chỉ khôi phục từ file do chính bạn sao lưu.</p>
        <p className="text-sm text-pencil">Ghi đè toàn bộ cấu hình hiện tại và đăng xuất mọi người dùng. Không hoàn tác được.</p>
        <input ref={input} type="file" accept="application/json,.json" aria-label="Chọn file sao lưu" className="block text-sm"
          onChange={(e) => pick(e.target.files?.[0])} />
        {err && <p role="alert" className="text-sm text-err">{err}</p>}
        {file && check.isPending && <p className="text-sm text-pencil"><Spinner /> Đang kiểm tra file...</p>}
        {file && preview && (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (typed === CONFIRM && (!preview.foreign || foreignOk)) restore.mutate(); }}>
            <p className="text-sm">{file.name}: {file.people} người dùng, {file.agents} máy, {file.invites} link mời.</p>
            {preview.notable.length > 0 && (
              <div role="note" className="rounded bg-warn-soft p-3 text-sm text-warn-text">
                <p className="font-medium">Những thay đổi đáng chú ý:</p>
                <ul className="list-disc pl-5">{preview.notable.map((n) => <li key={n}>{n}</li>)}</ul>
              </div>
            )}
            {preview.foreign && (
              <label className="flex min-h-[44px] items-start gap-2 text-sm text-err">
                <input type="checkbox" className="mt-1" checked={foreignOk} onChange={(e) => setForeignOk(e.target.checked)} />
                <span><strong>File này không phải do hub này tạo</strong> (hoặc đã bị sửa, hay SECRET_KEY đã đổi từ lúc sao lưu). Tôi hiểu rủi ro và vẫn muốn khôi phục từ file này.</span>
              </label>
            )}
            <div>
              <label htmlFor="restore-confirm" className="label">Gõ {CONFIRM} để xác nhận</label>
              <input id="restore-confirm" className="input max-w-[260px]" value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />
            </div>
            <button className="btn-danger" disabled={typed !== CONFIRM || restore.isPending || (preview.foreign && !foreignOk)}>
              {restore.isPending ? <Spinner /> : <Upload className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />} Khôi phục
            </button>
          </form>
        )}
      </div>
    </section>
  );
}
