import { useState } from "react";
import { toast } from "sonner";
import { CheckCircle2, AlertTriangle, XCircle, Info, ChevronDown, Copy, Wrench } from "lucide-react";
import type { Check, CheckStatus, Report } from "../types";
import { cn, copyText } from "../util";

const ST: Record<CheckStatus, { Icon: typeof Info; cls: string; label: string }> = {
  ok: { Icon: CheckCircle2, cls: "text-ok-text", label: "Đạt" },
  warn: { Icon: AlertTriangle, cls: "text-warn-text", label: "Cảnh báo" },
  fail: { Icon: XCircle, cls: "text-err", label: "Lỗi" },
  info: { Icon: Info, cls: "text-pencil", label: "Thông tin" },
};

const GROUPS: { title: string; ids: string[] }[] = [
  { title: "Kết nối USB", ids: ["usb_scan", "brother_usb_present", "usb_printer_interface", "usb_conflict"] },
  { title: "Hệ thống in", ids: ["spooler_running", "backend_sees_device", "queue_exists", "queue_uri_matches", "queue_enabled", "queue_accepting", "permissions"] },
  { title: "Driver", ids: ["driver_installed", "driver_matches_model", "driver_is_generic"] },
  { title: "Trạng thái máy in", ids: ["printer_state", "duplex_unit", "test_render"] },
];

function groupChecks(checks: Check[]): { title: string; items: Check[] }[] {
  const used = new Set<Check>();
  const out = GROUPS.map((g) => {
    const items = checks.filter((c) => g.ids.includes(c.id));
    items.forEach((c) => used.add(c));
    return { title: g.title, items };
  });
  const rest = checks.filter((c) => !used.has(c));
  if (rest.length) out.push({ title: "Khác", items: rest });
  return out.filter((g) => g.items.length);
}

function CheckRow({ c }: { c: Check }) {
  const [open, setOpen] = useState(c.status === "fail");
  const s = ST[c.status] ?? ST.info;
  return (
    <li className="py-2">
      <div className="flex items-start gap-2">
        <s.Icon className={cn("mt-0.5 h-4 w-4 shrink-0", s.cls)} aria-label={s.label} />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium">{c.title}{c.printer_id && <span className="ml-2 text-xs font-normal text-pencil">({c.printer_id})</span>}</div>
          {c.detail && <p className="text-xs text-pencil">{c.detail}</p>}
          {c.fix && (
            <div className="mt-1">
              <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="inline-flex items-center gap-1 text-xs font-medium text-graphite">
                <Wrench className="h-3 w-3" aria-hidden /> Cách khắc phục <ChevronDown className={cn("h-3 w-3 transition", open && "rotate-180")} aria-hidden />
              </button>
              {open && <p className="mt-1 whitespace-pre-wrap rounded-lg bg-sunken p-2 text-xs text-graphite">{c.fix}</p>}
            </div>
          )}
        </div>
      </div>
    </li>
  );
}

function Tri({ v }: { v: boolean | null }) {
  return v === null ? <span className="text-pencil">không rõ</span> : v ? <span className="text-ok-text">Có</span> : <span className="text-err">Không</span>;
}

export default function DiagnosticsView({ report }: { report: Report }) {
  const copy = async () => {
    if (await copyText(JSON.stringify(report, null, 2))) toast.success("Đã sao chép báo cáo");
    else toast.error("Không sao chép được");
  };
  const o = report.os;
  const osName = { linux: "Linux", darwin: "macOS", windows: "Windows" }[o.system] ?? o.system;
  const counts = (cs: Check[]) => cs.filter((c) => c.status === "fail").length;
  const fails = counts(report.checks) + counts(report.hub_checks ?? []);

  return (
    <div className="space-y-4 border-t border-rule pt-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1 text-sm">
          <div className="font-medium">{o.distro || osName} {o.release}</div>
          <div className="text-xs text-pencil">
            {osName} {o.version && `· ${o.version}`} · {o.arch} · agent v{report.agent_version} · {new Date(report.generated_at * 1000).toLocaleString("vi-VN")}
          </div>
        </div>
        <span className={cn("badge", fails ? "bg-err-soft text-err" : "bg-ok-soft text-ok-text")}>
          {fails ? `${fails} lỗi` : "Không có lỗi"}
        </span>
        <button className="btn-ghost btn-sm" onClick={copy}><Copy className="h-4 w-4" aria-hidden /> Sao chép báo cáo</button>
      </div>

      <div>
        <h3 className="mb-1 text-sm font-semibold">Thiết bị USB</h3>
        {report.devices.length === 0 ? (
          <p className="text-sm text-pencil">Không thấy thiết bị USB Brother nào.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-xs">
              <thead className="text-pencil">
                <tr>{["Thiết bị", "Serial", "Cổng", "Tốc độ", "Máy in", "Hàng đợi", "Driver", "Khớp"].map((h) => <th key={h} className="py-1 pr-3 font-medium">{h}</th>)}</tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {report.devices.map((d, i) => (
                  <tr key={i} className="align-top">
                    <td className="py-1.5 pr-3"><div className="font-medium">{d.product || "?"}</div><div className="text-pencil">{d.manufacturer} · {d.vendor_id}:{d.product_id}</div></td>
                    <td className="py-1.5 pr-3 font-mono">{d.serial || "—"}</td>
                    <td className="py-1.5 pr-3">{d.port}</td>
                    <td className="py-1.5 pr-3">{d.speed}</td>
                    <td className="py-1.5 pr-3">{d.is_printer_class ? "Có" : "Không"}</td>
                    <td className="py-1.5 pr-3">{d.queue ?? <span className="text-err">chưa có</span>}</td>
                    <td className="py-1.5 pr-3">{d.driver ?? "—"}</td>
                    <td className="py-1.5 pr-3 text-sm"><Tri v={d.driver_matches_model} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {groupChecks(report.checks).map((g) => (
        <div key={g.title}>
          <h3 className="text-sm font-semibold">{g.title}</h3>
          <ul className="divide-y divide-rule">{g.items.map((c, i) => <CheckRow key={c.id + i} c={c} />)}</ul>
        </div>
      ))}
      {report.hub_checks && report.hub_checks.length > 0 && (
        <div>
          <h3 className="text-sm font-semibold">Máy chủ</h3>
          <ul className="divide-y divide-rule">{report.hub_checks.map((c, i) => <CheckRow key={c.id + i} c={c} />)}</ul>
        </div>
      )}
    </div>
  );
}
