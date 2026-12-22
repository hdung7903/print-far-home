import { useEffect, useState } from "react";

export type View = "dashboard" | "print" | "jobs" | "people" | "devices" | "settings" | "iphone" | "queue" | "scan";
const ALIAS: Record<string, View> = {
  history: "jobs", jobs: "jobs", print: "print", devices: "devices", settings: "settings", iphone: "iphone", scan: "scan",
  dashboard: "dashboard", people: "people", queue: "queue",
};

export type Route = { view: View | null; params: URLSearchParams };

/** Hash routes: "#/print?shared=1", "#/iphone". Old "#print" style still parses. */
export function parseHash(hash: string = location.hash): Route {
  const raw = hash.replace(/^#\/?/, "");
  const [path, query = ""] = raw.split("?");
  return { view: ALIAS[path] ?? null, params: new URLSearchParams(query) };
}

export function go(view: View, params?: Record<string, string>) {
  const q = params && Object.keys(params).length ? `?${new URLSearchParams(params)}` : "";
  location.hash = `/${view === "jobs" ? "history" : view}${q}`;
}

/** Re-renders on hash change and returns the current query params of the hash. */
export function useHashParams(): URLSearchParams {
  const [p, setP] = useState(() => parseHash().params);
  useEffect(() => {
    const on = () => setP(parseHash().params);
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return p;
}

/** Drop query params from the hash without adding a history entry or firing hashchange. */
export function clearHashParams(view: View = "print") {
  history.replaceState(null, "", `${location.pathname}${location.search}#/${view}`);
}
