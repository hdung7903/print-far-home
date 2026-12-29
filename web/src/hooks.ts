import { useEffect, useState } from "react";

/** Reactive matchMedia. */
export function useMedia(query: string): boolean {
  const [on, setOn] = useState(() => typeof matchMedia === "function" && matchMedia(query).matches);
  useEffect(() => {
    if (typeof matchMedia !== "function") return;
    const m = matchMedia(query);
    const h = () => setOn(m.matches);
    h();
    m.addEventListener("change", h);
    return () => m.removeEventListener("change", h);
  }, [query]);
  return on;
}

/** Desktop layout (top bar + two columns) starts at 1024px. */
export const useDesktop = () => useMedia("(min-width: 1024px)");
export const usePrefersReducedMotion = () => useMedia("(prefers-reduced-motion: reduce)");
