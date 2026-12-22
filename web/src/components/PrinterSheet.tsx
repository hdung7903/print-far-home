import { Link } from "./Link";
import type { Printer } from "../types";
import { cn } from "../util";
import { ConnIcon, TONE_DOT, TONE_TEXT, printerStatus } from "./Badges";
import { CapsSummary } from "./CapsSummary";
import { Sheet } from "./ui";

export const pkey = (p: Printer) => `${p.agent_id}::${p.id}`;

export default function PrinterSheet({ open, onClose, printers, selected, onPick, isAdmin }: {
  open: boolean; onClose: () => void; printers: Printer[]; selected?: string; onPick: (p: Printer) => void; isAdmin: boolean;
}) {
  return (
    <Sheet open={open} onClose={onClose} title="Chọn máy in">
      {printers.length === 0 ? (
        <p className="text-sm text-muted">
          Chưa có máy in nào. {isAdmin ? <>Thêm máy ở trang <Link to="devices" onClick={onClose}>Thiết bị</Link>.</> : "Liên hệ chủ máy để được hỗ trợ."}
        </p>
      ) : (
        <ul role="radiogroup" aria-label="Máy in" className="-my-1 divide-y divide-line">
          {printers.map((p) => {
            const st = printerStatus(p);
            const active = st.usable && pkey(p) === selected;
            return (
              <li key={pkey(p)}>
                <button
                  role="radio" aria-checked={active} disabled={!st.usable} onClick={() => { onPick(p); onClose(); }}
                  className={cn("flex min-h-[56px] w-full items-start gap-3 py-3 text-left disabled:opacity-55")}
                >
                  <span className={cn("mt-1.5 h-4 w-4 shrink-0 rounded-full border", active ? "border-[5px] border-ink" : "border-line-strong")} aria-hidden />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2">
                      <ConnIcon c={p.connection} className="h-4 w-4 shrink-0 text-muted" />
                      <span className="truncate font-medium">{p.name}</span>
                    </span>
                    <span className="mt-0.5 flex items-center gap-1.5 text-sm">
                      <span className={cn("h-2 w-2 rounded-full", TONE_DOT[st.tone])} aria-hidden />
                      <span className={TONE_TEXT[st.tone]}>{st.label}</span>
                      <span className="truncate text-muted">· {p.agent_name}</span>
                    </span>
                    {!p.online && <span className="mt-0.5 block text-xs text-muted">Máy tính đang tắt, lệnh in sẽ chờ đến khi bật lại{!isAdmin && ". Liên hệ chủ máy nếu cần gấp"}</span>}
                    {p.state === "no_driver" && <span className="mt-0.5 block text-xs text-muted">Chưa cài driver nên chưa in được{!isAdmin && ". Liên hệ chủ máy"}</span>}
                    {p.online && p.state === "stopped" && !isAdmin && <span className="mt-0.5 block text-xs text-muted">Liên hệ chủ máy để xử lý</span>}
                    <span className="mt-1 block"><CapsSummary caps={p.capabilities} /></span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </Sheet>
  );
}
