import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, Loader2, RefreshCw } from "lucide-react";
import { api } from "../api";
import type { Agent } from "../types";
import { Sheet } from "./ui";
import { cn, copyText } from "../util";

const LEVEL = /\b(ERROR|CRITICAL|Traceback)\b|\bWARNING\b/;

function lineTone(line: string): string {
  const m = LEVEL.exec(line);
  if (!m) return "";
  return m[0] === "WARNING" ? "bg-warn-soft text-warn-text" : "bg-err-soft text-err";
}

/** Read-only tail of an agent's log file, fetched on demand through the hub (never stored there). */
export default function AgentLogsSheet({ agent, onClose }: { agent: Agent; onClose: () => void }) {
  const [lines, setLines] = useState(300);
  const q = useQuery({
    queryKey: ["agent-logs", agent.id, lines],
    queryFn: () => api.agentLogs(agent.id, lines),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (q.data?.ok && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [q.data]);

  const text = q.data?.ok ? q.data.text : "";
  const error = q.isError ? (q.error as Error).message : q.data && !q.data.ok ? q.data.error || "Không đọc được nhật ký" : "";
  const busy = q.isFetching;

  return (
    <Sheet open onClose={onClose} title={`Nhật ký · ${agent.name}`} wide>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <button className="btn-ghost btn-sm" disabled={busy} onClick={() => q.refetch()}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <RefreshCw className="h-4 w-4" aria-hidden />} Làm mới
        </button>
        <button className="btn-ghost btn-sm" disabled={!text}
          onClick={async () => { (await copyText(text)) ? toast.success("Đã sao chép nhật ký") : toast.error("Không sao chép được"); }}>
          <Copy className="h-4 w-4" aria-hidden /> Sao chép
        </button>
        <label className="ml-auto flex items-center gap-2 text-sm text-pencil">
          Số dòng
          <select className="input !min-h-[36px] !w-auto !py-1" value={lines} onChange={(e) => setLines(Number(e.target.value))}>
            <option value={300}>300</option>
            <option value={1000}>1000</option>
          </select>
        </label>
      </div>
      {q.data?.path && <p className="mb-2 break-all font-mono text-xs text-pencil">{q.data.path}</p>}
      {error && <p role="alert" className="mb-2 rounded-xl border border-err bg-err-soft p-3 text-sm text-err">{error}</p>}
      {busy && !text && !error && <p role="status" className="text-sm text-pencil">Đang lấy nhật ký từ máy tính…</p>}
      {text && (
        <pre ref={box} tabIndex={0} aria-label="Nội dung nhật ký"
          className={cn("max-h-[60vh] overflow-auto rounded-xl border border-rule bg-sunken p-2 font-mono text-xs leading-5 text-graphite", busy && "opacity-60")}>
          {text.split("\n").map((l, i) => (
            <div key={i} className={cn("whitespace-pre-wrap break-all px-1", lineTone(l))}>{l || " "}</div>
          ))}
        </pre>
      )}
    </Sheet>
  );
}
