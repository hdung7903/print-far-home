import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { api } from "../api";
import type { Dashboard, Printer } from "../types";
import { ApprovalActions, pendingMeta } from "../components/Approval";
import { TONE_DOT, TONE_TEXT, printerStatus } from "../components/Badges";
import { PageTitle, Spinner } from "../components/ui";
import { go } from "../route";
import { cn, nf, relTime } from "../util";

function Section({ title, children, aside }: { title: string; children: React.ReactNode; aside?: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <div className="flex items-baseline justify-between gap-2">
        <h2 className="text-lg">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

function Stat({ label, value, tone }: { label: string; value: number; tone?: "err" }) {
  return (
    <div className="px-4 py-3">
      <div className={cn("text-3xl font-semibold leading-tight", tone === "err" && value > 0 && "text-err")}>{nf(value)}</div>
      <div className="text-xs text-pencil">{label}</div>
    </div>
  );
}

function PrinterRows({ d }: { d: Dashboard }) {
  if (d.printers.length === 0) {
    return <p className="card p-4 text-sm text-pencil">Chưa có máy in nào. Ghép nối máy tính ở trang Thiết bị.</p>;
  }
  return (
    <ul className="card divide-y divide-rule">
      {d.printers.map((p) => {
        const st = printerStatus({ online: p.online, state: p.state, message: p.message } as Printer);
        return (
          <li key={`${p.agent_id}/${p.printer_id}`} className="flex items-center gap-3 px-4 py-3">
            <div className="min-w-0 flex-1">
              <div className="truncate font-medium">{p.name}</div>
              <div className="truncate text-xs text-pencil">{p.agent_name}</div>
            </div>
            {p.driver_generic && (
              <span className="badge tone-warn shrink-0" title={p.driver_hint}>Driver chung</span>
            )}
            <span className={cn("flex shrink-0 items-center gap-1.5 text-sm", TONE_TEXT[st.tone])}>
              <span className={cn("h-2 w-2 rounded-full", TONE_DOT[st.tone])} aria-hidden />
              {st.label}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

export default function DashboardPage() {
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: api.dashboard, refetchInterval: 10000 });
  const pending = useQuery({ queryKey: ["pending"], queryFn: api.pendingJobs, refetchInterval: 10000 });
  const d = dash.data;
  const maxPages = Math.max(1, ...(d?.top_people_30d.map((p) => p.pages) ?? [1]));

  return (
    <div className="mx-auto max-w-5xl">
      <PageTitle aside={dash.isFetching && d ? <Spinner className="h-4 w-4 text-pencil" /> : undefined}>Tổng quan</PageTitle>
      {dash.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
      {dash.isError && <p role="alert" className="text-sm text-err">{(dash.error as Error).message}</p>}
      {d && (
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="space-y-6">
            {d.alerts.length > 0 && (
              <Section title="Cần chú ý">
                <ul className="space-y-2" role="list">
                  {d.alerts.map((a, i) => (
                    <li key={i} className={cn("rounded p-3 text-sm", a.level === "error" ? "bg-err-soft text-err" : "bg-warn-soft text-warn-text")}>
                      <span className="font-semibold">{a.level === "error" ? "Lỗi" : "Cảnh báo"}: </span>{a.text}
                      <span className="ml-1 text-xs opacity-80">({relTime(a.since)})</span>
                    </li>
                  ))}
                </ul>
              </Section>
            )}

            <Section title="Chờ duyệt" aside={<span className="text-xs text-pencil">{pending.data?.length ?? d.pending_approval} lệnh</span>}>
              {(pending.data?.length ?? 0) === 0 ? (
                <p className="card p-4 text-sm text-pencil">Không có lệnh nào đang chờ duyệt.</p>
              ) : (
                <ul className="card divide-y divide-rule">
                  {pending.data!.map((j) => (
                    <li key={j.id} className="px-4 py-3">
                      <div className="truncate font-medium">{j.filename}</div>
                      <div className="text-xs text-pencil">{pendingMeta(j)}{j.printer_id ? ` · ${j.printer_id}` : ""}</div>
                      <ApprovalActions job={j} />
                    </li>
                  ))}
                </ul>
              )}
            </Section>

            {d.pending_pairing > 0 && (
              <button onClick={() => go("devices")} className="card flex w-full items-center justify-between gap-3 px-4 py-3 text-left hover:bg-sunken">
                <span><span className="font-medium">{d.pending_pairing} máy tính đang chờ ghép nối</span><span className="block text-xs text-pencil">Mở trang Thiết bị để xem mã và đồng ý.</span></span>
                <ChevronRight className="h-5 w-5 shrink-0 text-pencil" aria-hidden strokeWidth={1.75} />
              </button>
            )}
          </div>

          <div className="space-y-6">
            <Section title="Hôm nay">
              <div className="card grid grid-cols-3 divide-x divide-rule">
                <Stat label="Lệnh in" value={d.today.jobs} />
                <Stat label="Trang" value={d.today.pages} />
                <Stat label="Lỗi" value={d.today.failed} tone="err" />
              </div>
            </Section>

            <Section title="Máy in"><PrinterRows d={d} /></Section>

            <Section title="Theo người, tháng này" aside={<span className="text-xs text-pencil">{d.monthly?.month}</span>}>
              {!d.monthly || d.monthly.people.length === 0 ? (
                <p className="card p-4 text-sm text-pencil">Chưa có lượt in nào trong tháng.</p>
              ) : (
                <div className="card overflow-x-auto">
                  <table className="w-full text-sm">
                    <caption className="sr-only">Số lệnh và số trang của từng người trong tháng {d.monthly.month}</caption>
                    <thead><tr className="border-b border-rule text-left text-xs text-pencil">
                      <th scope="col" className="px-4 py-2 font-medium">Người</th>
                      <th scope="col" className="px-2 py-2 text-right font-medium">Lệnh</th>
                      <th scope="col" className="px-2 py-2 text-right font-medium">Trang</th>
                      <th scope="col" className="px-2 py-2 text-right font-medium">Màu</th>
                      <th scope="col" className="px-4 py-2 text-right font-medium">Đen trắng</th>
                    </tr></thead>
                    <tbody className="divide-y divide-rule tabular-nums">
                      {d.monthly.people.map((p) => (
                        <tr key={p.name}>
                          <th scope="row" className="max-w-[10rem] truncate px-4 py-2 text-left font-normal">{p.name}</th>
                          <td className="px-2 py-2 text-right">{nf(p.jobs)}</td>
                          <td className="px-2 py-2 text-right font-medium">{nf(p.pages)}</td>
                          <td className="px-2 py-2 text-right">{nf(p.color_pages)}</td>
                          <td className="px-4 py-2 text-right">{nf(p.mono_pages)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Section>

            <Section title="Người in nhiều nhất" aside={<span className="text-xs text-pencil">30 ngày qua</span>}>
              {d.top_people_30d.length === 0 ? (
                <p className="card p-4 text-sm text-pencil">Chưa có lượt in nào trong 30 ngày.</p>
              ) : (
                <ol className="card divide-y divide-rule">
                  {d.top_people_30d.map((p) => (
                    <li key={p.name} className="px-4 py-2.5">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="truncate">{p.name}</span>
                        <span className="shrink-0 text-sm font-medium">{nf(p.pages)} trang</span>
                      </div>
                      <div className="mt-1.5 h-1 rounded-full bg-sunken" aria-hidden><div className="h-full rounded-full bg-pencil-deep" style={{ width: `${Math.max(3, (p.pages / maxPages) * 100)}%` }} /></div>
                    </li>
                  ))}
                </ol>
              )}
            </Section>
          </div>
        </div>
      )}
    </div>
  );
}
