export type View = "print" | "jobs" | "devices" | "settings" | "iphone";
const ALIAS: Record<string, View> = { history: "jobs", jobs: "jobs", print: "print", devices: "devices", settings: "settings", iphone: "iphone" };

export type Route = { view: View | null; params: URLSearchParams };

/** Hash routes: "#/print?shared=1", "#/iphone". Old "#print" style still parses. */
export function parseHash(hash: string = location.hash): Route {
  const raw = hash.replace(/^#\/?/, "");
  const [path, query = ""] = raw.split("?");
  return { view: ALIAS[path] ?? null, params: new URLSearchParams(query) };
}

export function go(view: View) {
  location.hash = `/${view === "jobs" ? "history" : view}`;
}

/** Drop query params from the hash without adding a history entry or firing hashchange. */
export function clearHashParams(view: View = "print") {
  history.replaceState(null, "", `${location.pathname}${location.search}#/${view}`);
}
