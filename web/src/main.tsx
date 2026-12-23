import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "sonner";
import "@fontsource/be-vietnam-pro/400.css";
import "@fontsource/be-vietnam-pro/500.css";
import "@fontsource/be-vietnam-pro/600.css";
import App from "./App";
import "./index.css";

if (location.search.includes("debug=layout")) void import("./layoutDebug").then((m) => m.initLayoutDebug());

const qc = new QueryClient({
  defaultOptions: { queries: { retry: false, refetchOnWindowFocus: true, staleTime: 1000 } },
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={qc}>
      <App />
      <Toaster
        position="top-center" closeButton offset="calc(env(safe-area-inset-top) + 8px)"
        toastOptions={{ style: { borderRadius: "10px", fontFamily: "inherit", fontSize: "15px", background: "rgb(var(--surface))", color: "rgb(var(--ink))", border: "1px solid rgb(var(--line-strong))", boxShadow: "none" } }}
      />
    </QueryClientProvider>
  </React.StrictMode>,
);

// Service worker only handles the Android share target; register in production builds only.
if ("serviceWorker" in navigator && import.meta.env.PROD) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => { /* share target is optional */ });
  });
}
