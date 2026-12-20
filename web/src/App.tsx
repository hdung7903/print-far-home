import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Printer as PrinterIcon, ListOrdered, Cpu, LogOut, Loader2 } from "lucide-react";
import { api, setUnauthHandler } from "./api";
import { cn } from "./util";
import Login from "./pages/Login";
import PrintPage from "./pages/PrintPage";
import JobsPage from "./pages/JobsPage";
import DevicesPage from "./pages/DevicesPage";

export type View = "print" | "jobs" | "devices";

const NAV: { id: View; label: string; icon: typeof PrinterIcon }[] = [
  { id: "print", label: "In tài liệu", icon: PrinterIcon },
  { id: "jobs", label: "Hàng đợi", icon: ListOrdered },
  { id: "devices", label: "Máy in & thiết bị", icon: Cpu },
];

function viewFromHash(): View {
  const h = location.hash.replace("#", "");
  return h === "jobs" || h === "devices" ? h : "print";
}

export default function App() {
  const qc = useQueryClient();
  const [view, setViewState] = useState<View>(viewFromHash());
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });

  useEffect(() => {
    setUnauthHandler(() => {
      qc.setQueryData(["me"], undefined);
      qc.invalidateQueries({ queryKey: ["me"] });
    });
    const onHash = () => setViewState(viewFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [qc]);

  const setView = (v: View) => {
    location.hash = v;
    setViewState(v);
  };

  const logout = async () => {
    try {
      await api.logout();
    } finally {
      qc.clear();
      qc.invalidateQueries({ queryKey: ["me"] });
    }
  };

  if (me.isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center" role="status" aria-label="Đang tải">
        <Loader2 className="h-8 w-8 animate-spin text-indigo-600" />
      </div>
    );
  }
  if (me.isError || !me.data) {
    return <Login onDone={() => qc.invalidateQueries({ queryKey: ["me"] })} />;
  }

  return (
    <div className="min-h-screen md:flex">
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900 md:flex">
        <div className="mb-6 flex items-center gap-2 px-2 text-lg font-semibold">
          <PrinterIcon className="h-6 w-6 text-indigo-600" aria-hidden />
          Print Far Home
        </div>
        <nav aria-label="Điều hướng chính" className="flex flex-1 flex-col gap-1">
          {NAV.map((n) => (
            <button
              key={n.id}
              onClick={() => setView(n.id)}
              aria-current={view === n.id ? "page" : undefined}
              className={cn(
                "flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium",
                view === n.id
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
          </div>
          <button onClick={logout} className="btn-ghost !min-h-[36px] !px-3" aria-label="Đăng xuất">
            <LogOut className="h-4 w-4" aria-hidden />
          </button>
        </header>
        <main className="mx-auto w-full max-w-4xl flex-1 p-4 pb-24 md:p-8 md:pb-8">
          {view === "print" && <PrintPage me={me.data} goDevices={() => setView("devices")} goJobs={() => setView("jobs")} />}
          {view === "jobs" && <JobsPage />}
          {view === "devices" && <DevicesPage />}
        </main>
        <nav
          aria-label="Điều hướng chính"
          className="fixed inset-x-0 bottom-0 z-20 grid grid-cols-3 border-t border-slate-200 bg-white pb-[env(safe-area-inset-bottom)] dark:border-slate-800 dark:bg-slate-900 md:hidden"
        >
          {NAV.map((n) => (
            <button
              key={n.id}
              onClick={() => setView(n.id)}
              aria-current={view === n.id ? "page" : undefined}
              className={cn(
                "flex flex-col items-center gap-0.5 py-2 text-[11px] font-medium",
                view === n.id ? "text-indigo-600 dark:text-indigo-400" : "text-slate-500 dark:text-slate-400",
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
