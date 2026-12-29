import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "sonner";
import App from "./App";
import "./styles/fonts.css";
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
        toastOptions={{ style: { borderRadius: "10px", fontFamily: "inherit", fontSize: "15px", background: "rgb(var(--paper))", color: "rgb(var(--graphite))", border: "1px solid rgb(var(--rule))", boxShadow: "var(--shadow-sheet)" } }}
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
