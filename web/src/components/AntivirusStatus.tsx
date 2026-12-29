import { useQuery } from "@tanstack/react-query";
import { ShieldCheck, ShieldAlert, ShieldOff } from "lucide-react";
import { api } from "../api";
import { cn } from "../util";

const MODE: Record<string, string> = { required: "bắt buộc", warn: "chỉ cảnh báo", off: "" };

/** Admin-only line: is ClamAV scanning on, which clamd/signature database, or why it fails. */
export default function AntivirusStatus() {
  const q = useQuery({ queryKey: ["antivirus"], queryFn: api.antivirus, refetchInterval: 60000 });
  if (q.isLoading) return null;
  if (q.isError || !q.data) return <p className="text-sm text-pencil">Không đọc được trạng thái quét virus.</p>;
  const s = q.data;
  const bad = s.enabled && !s.ok;
  const Icon = !s.enabled ? ShieldOff : bad ? ShieldAlert : ShieldCheck;
  return (
    <section aria-label="Quét virus" className="flex items-start gap-2 rounded-xl bg-sunken p-3 text-sm">
      <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", !s.enabled ? "text-pencil" : bad ? "text-err" : "text-ok-text")} aria-hidden />
      <div className="min-w-0">
        <div className="font-medium">
          Quét virus: {s.enabled ? "bật" : "tắt"}
          {s.enabled && <span className="ml-1 font-normal text-pencil">({MODE[s.mode]})</span>}
        </div>
        {!s.enabled && <p className="text-xs text-pencil">File tải lên chưa được quét mã độc. Đặt CLAMD_HOST để bật (xem hướng dẫn quét virus).</p>}
        {s.enabled && s.ok && (
          <p className="text-xs text-pencil">
            {s.version}{s.signatures ? ` · ${s.signatures.toLocaleString("vi-VN")} mẫu` : ""}{s.db_date ? ` · cơ sở dữ liệu ${s.db_date}` : ""}
          </p>
        )}
        {bad && <p role="alert" className="text-xs text-err">{s.error || "Không kết nối được clamd"}</p>}
      </div>
    </section>
  );
}
