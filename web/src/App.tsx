import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Printer as PrinterIcon, History, Cpu, LogOut, Settings as SettingsIcon, LayoutDashboard, Users, Ellipsis, ListOrdered, ScanLine, KeyRound } from "lucide-react";
import { api, setUnauthHandler } from "./api";
import { cn } from "./util";
import { go, parseHash, useHashParams, type View } from "./route";
import Login, { ShareDisabled } from "./pages/Login";
import PrintPage from "./pages/PrintPage";
import JobsPage from "./pages/JobsPage";
import DevicesPage from "./pages/DevicesPage";
import SettingsPage from "./pages/SettingsPage";
import DashboardPage from "./pages/DashboardPage";
import QueuePage from "./pages/QueuePage";
import PeoplePage from "./pages/PeoplePage";
import ScanPage from "./pages/ScanPage";
import IphonePage from "./pages/IphonePage";
import InvitePage from "./pages/InvitePage";
import SetupWizard from "./pages/SetupWizard";
import Wordmark from "./components/Wordmark";
import { Sheet, Spinner } from "./components/ui";
import { PasskeyNudge, PasskeysSheet } from "./components/Passkeys";
import { passkeysUsable } from "./passkey";
import type { Role, WhoAmI } from "./types";

type NavItem = { id: View; label: string; icon: typeof PrinterIcon };
const NAV_ADMIN: NavItem[] = [
  { id: "dashboard", label: "Tổng quan", icon: LayoutDashboard },
  { id: "print", label: "In", icon: PrinterIcon },
  { id: "queue", label: "Hàng chờ", icon: ListOrdered },
  { id: "jobs", label: "Lịch sử", icon: History },
  { id: "people", label: "Người dùng", icon: Users },
  { id: "devices", label: "Thiết bị", icon: Cpu },
  { id: "settings", label: "Cài đặt", icon: SettingsIcon },
];
const NAV_USER: NavItem[] = [
  { id: "print", label: "In", icon: PrinterIcon },
  { id: "jobs", label: "Lịch sử", icon: History },
];

function viewFromHash(role: Role | null): View {
  const v = parseHash().view;
  if (!v) return role === "admin" ? "dashboard" : "print";
  if (v === "print" || v === "jobs" || v === "iphone" || v === "scan") return v;
  return role === "admin" ? v : "print";
}

function Centered({ children }: { children: React.ReactNode }) {
  return <div className="flex min-h-[100dvh] items-center justify-center p-4">{children}</div>;
}

export default function App() {
  const qc = useQueryClient();
  const who = useQuery({ queryKey: ["whoami"], queryFn: api.whoami });
  const role = who.data?.authenticated ? who.data.role : null;
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, enabled: !!role });
  const setup = useQuery({ queryKey: ["setup"], queryFn: api.setupStatus, enabled: role === "admin", retry: false });
  const [skipSetup, setSkipSetup] = useState(() => sessionStorage.getItem("pfh.setup.skip") === "1");
  const hashParams = useHashParams();
  const [moreOpen, setMoreOpen] = useState(false);
  const [pkOpen, setPkOpen] = useState(false);
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: api.dashboard, enabled: role === "admin", refetchInterval: 10000, retry: false });
  const pendingCount = dash.data?.pending_approval ?? 0;
  const scanners = useQuery({ queryKey: ["scanners"], queryFn: api.scanners, enabled: !!role, refetchInterval: 30000, retry: false });
  const canScan = !!scanners.data?.allowed && scanners.data.scanners.length > 0;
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

  const logout = async () => {
    try {
      const sub = await Promise.race([
        navigator.serviceWorker.ready.then((reg) => reg.pushManager.getSubscription()),
        new Promise<null>((resolve) => window.setTimeout(() => resolve(null), 2000)),
      ]);
      if (sub) {
        try { await api.pushUnsubscribe(sub.endpoint); } catch { /* best effort */ }
        await sub.unsubscribe();
      }
    } catch { /* push cleanup must not block logout */ }
    try {
      await api.logout();
    } finally {
      // Show the logged-out shape first so nothing re-fetches with the dead session, then drop everything else
      // (keep the whoami query itself: clear() would orphan its observer and the login page never showed up).
      qc.setQueryData(["whoami"], (old: WhoAmI | undefined) => (old ? { ...old, authenticated: false, role: null } : old));
      await qc.cancelQueries({ predicate: (q) => q.queryKey[0] !== "whoami" });
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "whoami" });
      qc.invalidateQueries({ queryKey: ["whoami"] });
    }
  };

  if (who.isLoading) {
    return <Centered><Spinner className="h-6 w-6 text-muted" /></Centered>;
  }
  if (who.isError || !who.data) {
    return (
      <Centered>
        <div className="w-full max-w-sm space-y-3">
          <Wordmark className="text-lg" />
          <div className="card space-y-3 p-5">
            <p role="alert" className="text-sm text-err">{(who.error as Error | null)?.message ?? "Không kết nối được tới máy chủ"}</p>
            <button className="btn-primary" onClick={() => who.refetch()}>Thử lại</button>
          </div>
        </div>
      </Centered>
    );
  }
  const isAdminChannel = who.data.channel === "admin";
  if (!isAdminChannel && /^#\/?invite(\?|$)/.test(location.hash)) return <InvitePage />;
  if (!role) {
    const inviteInvalid = hashParams.get("invite") === "invalid";
    if (!isAdminChannel && !who.data.share_enabled) return <ShareDisabled inviteInvalid={inviteInvalid} />;
    return <Login admin={isAdminChannel} inviteInvalid={inviteInvalid} who={who.data} onDone={() => qc.invalidateQueries({ queryKey: ["whoami"] })} />;
  }
  if (me.isLoading || !me.data) {
    return <Centered><Spinner className="h-6 w-6 text-muted" /></Centered>;
  }

  const isAdmin = role === "admin";
  if (isAdmin && setup.data && !setup.data.done && !skipSetup) {
    return (
      <SetupWizard
        status={setup.data}
        onLeave={() => { sessionStorage.setItem("pfh.setup.skip", "1"); setSkipSetup(true); }}
        onDone={() => qc.invalidateQueries({ queryKey: ["setup"] })}
      />
    );
  }

  const pkOk = !isAdmin && passkeysUsable(who.data);
  const base = isAdmin ? NAV_ADMIN : NAV_USER;
  const NAV: NavItem[] = canScan ? base.flatMap((n) => (n.id === "print" ? [n, { id: "scan" as View, label: "Quét", icon: ScanLine }] : [n])) : base;
  const cur: View = view === "iphone" || NAV.some((n) => n.id === view) ? view : isAdmin ? "dashboard" : "print";
  const home: View = isAdmin ? "dashboard" : "print";
  const MOBILE_MAIN = NAV.length > 2 ? NAV.slice(0, 3) : NAV;
  const MORE = NAV.length > 2 ? NAV.slice(3) : [];
  const moreActive = MORE.some((n) => n.id === cur);
  const badge = (id: View) => (id === "dashboard" && pendingCount > 0 ? (
    <span className="absolute right-[calc(50%-26px)] top-1 min-w-[18px] rounded-full bg-ink px-1 text-center text-[11px] font-semibold leading-[18px] text-on-ink" aria-label={`${pendingCount} lệnh chờ duyệt`}>{pendingCount}</span>
  ) : null);

  return (
    <div className="min-h-[100dvh] md:pl-rail">
      <aside className="fixed inset-y-0 left-0 z-20 hidden w-rail flex-col items-center border-r border-line bg-paper py-4 md:flex">
        <a href={`#/${home}`} aria-label="Print Far Home" className="mb-6 flex h-10 w-10 items-center justify-center rounded bg-ink text-on-ink">
          <PrinterIcon className="h-5 w-5" aria-hidden strokeWidth={1.75} />
        </a>
        <nav aria-label="Điều hướng chính" className="flex flex-1 flex-col gap-1">
          {NAV.map((n) => (
            <button
              key={n.id} onClick={() => go(n.id)} aria-current={cur === n.id ? "page" : undefined}
              className={cn("relative flex w-[64px] flex-col items-center gap-1 rounded py-2 text-xs font-medium", cur === n.id ? "bg-sunken text-ink" : "text-muted hover:bg-sunken hover:text-ink")}
            >
              <n.icon className="h-5 w-5" aria-hidden strokeWidth={1.75} />
              {n.label}
              {badge(n.id)}
            </button>
          ))}
        </nav>
        {pkOk && (
          <button onClick={() => setPkOpen(true)} className="mb-1 flex w-[64px] flex-col items-center gap-1 rounded py-2 text-xs font-medium text-muted hover:bg-sunken hover:text-ink">
            <KeyRound className="h-5 w-5" aria-hidden strokeWidth={1.75} />
            Passkey
          </button>
        )}
        <button onClick={logout} className="flex w-[64px] flex-col items-center gap-1 rounded py-2 text-xs font-medium text-muted hover:bg-sunken hover:text-ink">
          <LogOut className="h-5 w-5" aria-hidden strokeWidth={1.75} />
          Thoát
        </button>
      </aside>

      <header className="flex items-center justify-between border-b border-line px-4 pb-2 pt-[calc(0.5rem+env(safe-area-inset-top))] md:hidden">
        <div className="flex items-center gap-2">
          <Wordmark />
          {isAdmin && <span className="badge tone-mute">Quản trị</span>}
          {!isAdmin && me.data.person && <span className="text-sm text-muted">{me.data.person.name}</span>}
        </div>
        <div className="flex items-center">
          {pkOk && (
            <button onClick={() => setPkOpen(true)} className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-muted" aria-label="Passkey của tôi">
              <KeyRound className="h-5 w-5" aria-hidden strokeWidth={1.75} />
            </button>
          )}
          <button onClick={logout} className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-muted" aria-label="Đăng xuất">
            <LogOut className="h-5 w-5" aria-hidden strokeWidth={1.75} />
          </button>
        </div>
      </header>
      {pkOk && <PasskeyNudge onManage={() => setPkOpen(true)} />}
      {pkOk && <PasskeysSheet open={pkOpen} onClose={() => setPkOpen(false)} />}

      {isAdmin && setup.data && !setup.data.done && skipSetup && (
        <div className="flex items-center justify-between gap-3 border-b border-line bg-warn-soft px-4 py-2 text-sm text-warn">
          <span>Thiết lập lần đầu chưa xong.</span>
          <button className="font-medium underline underline-offset-2" onClick={() => { sessionStorage.removeItem("pfh.setup.skip"); setSkipSetup(false); }}>Tiếp tục</button>
        </div>
      )}

      <main className="p-4 pb-[calc(var(--nav-h)+var(--safe-bottom)+1rem)] md:p-8 md:pb-8">
        {isAdmin && cur === "dashboard" && <DashboardPage />}
        {isAdmin && cur === "people" && <PeoplePage />}
        {isAdmin && cur === "queue" && <QueuePage />}
        {cur === "print" && <PrintPage me={me.data} />}
        {cur === "scan" && <ScanPage scanners={scanners.data?.scanners ?? []} />}
        {cur === "jobs" && <JobsPage role={role} />}
        {cur === "iphone" && <IphonePage me={me.data} />}
        {isAdmin && cur === "devices" && <DevicesPage />}
        {isAdmin && cur === "settings" && <SettingsPage />}
      </main>

      <nav
        aria-label="Điều hướng chính"
        className={cn("fixed inset-x-0 bottom-0 z-20 grid border-t border-line bg-surface pb-safe md:hidden", ({ 2: "grid-cols-2", 3: "grid-cols-3", 4: "grid-cols-4" } as Record<number, string>)[MOBILE_MAIN.length + (MORE.length ? 1 : 0)] ?? "grid-cols-4")}
      >
        {MOBILE_MAIN.map((n) => (
          <button
            key={n.id} onClick={() => go(n.id)} aria-current={cur === n.id ? "page" : undefined}
            className={cn("relative flex h-nav flex-col items-center justify-center gap-0.5 text-xs font-medium", cur === n.id ? "text-ink" : "text-muted")}
          >
            {cur === n.id && <span className="absolute inset-x-6 top-0 h-0.5 bg-ink" aria-hidden />}
            <n.icon className="h-5 w-5" aria-hidden strokeWidth={1.75} />
            {n.label}
            {badge(n.id)}
          </button>
        ))}
        {MORE.length > 0 && (
          <button
            onClick={() => setMoreOpen(true)} aria-haspopup="dialog"
            className={cn("relative flex h-nav flex-col items-center justify-center gap-0.5 text-xs font-medium", moreActive ? "text-ink" : "text-muted")}
          >
            {moreActive && <span className="absolute inset-x-6 top-0 h-0.5 bg-ink" aria-hidden />}
            <Ellipsis className="h-5 w-5" aria-hidden strokeWidth={1.75} />
            Thêm
          </button>
        )}
      </nav>

      <Sheet open={moreOpen} onClose={() => setMoreOpen(false)} title="Thêm">
        <ul className="-my-2 divide-y divide-line">
          {MORE.map((n) => (
            <li key={n.id}>
              <button className="flex min-h-[52px] w-full items-center gap-3 text-left" aria-current={cur === n.id ? "page" : undefined}
                onClick={() => { setMoreOpen(false); go(n.id); }}>
                <n.icon className="h-5 w-5 text-muted" aria-hidden strokeWidth={1.75} />
                <span className={cn(cur === n.id && "font-semibold")}>{n.label}</span>
              </button>
            </li>
          ))}
        </ul>
      </Sheet>
    </div>
  );
}
