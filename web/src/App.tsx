import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Printer as PrinterIcon, ListOrdered, Cpu, LogOut, Loader2, Settings as SettingsIcon, ShieldCheck } from "lucide-react";
import { api, setUnauthHandler } from "./api";
import { cn } from "./util";
import Login, { ShareDisabled } from "./pages/Login";
import PrintPage from "./pages/PrintPage";
import JobsPage from "./pages/JobsPage";
import DevicesPage from "./pages/DevicesPage";
import SettingsPage from "./pages/SettingsPage";
import type { Role } from "./types";

export type View = "print" | "jobs" | "devices" | "settings";

type NavItem = { id: View; label: string; icon: typeof PrinterIcon };
const NAV_ADMIN: NavItem[] = [
  { id: "print", label: "In", icon: PrinterIcon },
  { id: "jobs", label: "Lịch sử in", icon: ListOrdered },
  { id: "devices", label: "Thiết bị", icon: Cpu },
  { id: "settings", label: "Cài đặt", icon: SettingsIcon },
];
const NAV_USER: NavItem[] = [
  { id: "print", label: "In", icon: PrinterIcon },
  { id: "jobs", label: "Lịch sử của tôi", icon: ListOrdered },
];

function viewFromHash(role: Role | null): View {
  const h = location.hash.replace("#", "");
  const allowed = (role === "admin" ? NAV_ADMIN : NAV_USER).map((n) => n.id);
  return (allowed as string[]).includes(h) ? (h as View) : "print";
}

export default function App() {
  const qc = useQueryClient();
  const who = useQuery({ queryKey: ["whoami"], queryFn: api.whoami });
  const role = who.data?.authenticated ? who.data.role : null;
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, enabled: !!role });
  const [view, setViewState] = useState<View>(() => viewFromHash(role));

  useEffect(() => {
    setUnauthHandler(() => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "whoami" });
      qc.invalidateQueries({ queryKey: ["whoami"] });
    });
  }, [qc]);

  useEffect(() => {
    const onHash = () => setViewState(viewFromHash(role));
    onHash();
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [role]);

  const setView = (v: View) => {
    location.hash = v;
    setViewState(v);
  };

  const logout = async () => {
    try {
      await api.logout();
    } finally {
      qc.clear();
      qc.invalidateQueries({ queryKey: ["whoami"] });
    }
  };

  if (who.isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center" role="status" aria-label="Đang tải">
        <Loader2 className="h-8 w-8 animate-spin text-indigo-600" />
      </div>
    );
  }
  if (who.isError || !who.data) {
    return (
      <div className="flex min-h-screen items-center justify-center p-4">
        <div className="card max-w-sm space-y-3 p-6 text-center">
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">{(who.error as Error | null)?.message ?? "Không kết nối được tới máy chủ"}</p>
          <button className="btn-primary" onClick={() => who.refetch()}>Thử lại</button>
        </div>
      </div>
    );
  }
  const isAdminChannel = who.data.channel === "admin";
  if (!role) {
    if (!isAdminChannel && !who.data.share_enabled) return <ShareDisabled />;
    return <Login admin={isAdminChannel} onDone={() => qc.invalidateQueries({ queryKey: ["whoami"] })} />;
  }
  if (me.isLoading || !me.data) {
    return (
      <div className="flex min-h-screen items-center justify-center" role="status" aria-label="Đang tải">
        <Loader2 className="h-8 w-8 animate-spin text-indigo-600" />
      </div>
    );
  }

  const isAdmin = role === "admin";
  const NAV = isAdmin ? NAV_ADMIN : NAV_USER;
  // Routes not allowed for the role never render: fall back to "print".
  const cur: View = NAV.some((n) => n.id === view) ? view : "print";
  const adminBadge = (
    <span className="badge bg-indigo-100 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300">
      <ShieldCheck className="h-3.5 w-3.5" aria-hidden /> Quản trị
    </span>
  );

  return (
    <div className="min-h-screen md:flex">
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900 md:flex">
        <div className="mb-6 px-2">
          <div className="flex items-center gap-2 text-lg font-semibold">
            <PrinterIcon className="h-6 w-6 text-indigo-600" aria-hidden />
            Print Far Home
          </div>
          {isAdmin && <div className="mt-2">{adminBadge}</div>}
        </div>
        <nav aria-label="Điều hướng chính" className="flex flex-1 flex-col gap-1">
          {NAV.map((n) => (
            <button
              key={n.id}
              onClick={() => setView(n.id)}
              aria-current={cur === n.id ? "page" : undefined}
              className={cn(
                "flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium",
                cur === n.id
                  ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300"
                  : "text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800",
              )}
            >
              <n.icon className="h-5 w-5" aria-hidden />
              {n.label}
            </button>
          ))}
        </nav>
        <button onClick={logout} className="btn-ghost justify-start">
          <LogOut className="h-4 w-4" aria-hidden /> Đăng xuất
        </button>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex items-center justify-between border-b border-slate-200 bg-white/90 px-4 py-3 backdrop-blur dark:border-slate-800 dark:bg-slate-900/90 md:hidden">
          <div className="flex items-center gap-2 font-semibold">
            <PrinterIcon className="h-5 w-5 text-indigo-600" aria-hidden /> Print Far Home
            {isAdmin && adminBadge}
          </div>
          <button onClick={logout} className="btn-ghost !min-h-[36px] !px-3" aria-label="Đăng xuất">
            <LogOut className="h-4 w-4" aria-hidden />
          </button>
        </header>
        <main className="mx-auto w-full max-w-4xl flex-1 p-4 pb-24 md:p-8 md:pb-8">
          {cur === "print" && <PrintPage me={me.data} goDevices={() => setView("devices")} goJobs={() => setView("jobs")} />}
          {cur === "jobs" && <JobsPage role={role} />}
          {isAdmin && cur === "devices" && <DevicesPage />}
          {isAdmin && cur === "settings" && <SettingsPage />}
        </main>
        <nav
          aria-label="Điều hướng chính"
          className={cn(
            "fixed inset-x-0 bottom-0 z-20 grid border-t border-slate-200 bg-white pb-[env(safe-area-inset-bottom)] dark:border-slate-800 dark:bg-slate-900 md:hidden",
            NAV.length === 4 ? "grid-cols-4" : "grid-cols-2",
          )}
        >
          {NAV.map((n) => (
            <button
              key={n.id}
              onClick={() => setView(n.id)}
              aria-current={cur === n.id ? "page" : undefined}
              className={cn(
                "flex flex-col items-center gap-0.5 py-2 text-[11px] font-medium",
                cur === n.id ? "text-indigo-600 dark:text-indigo-400" : "text-slate-500 dark:text-slate-400",
              )}
            >
              <n.icon className="h-5 w-5" aria-hidden />
              {n.label}
            </button>
          ))}
        </nav>
      </div>
    </div>
  );
}
