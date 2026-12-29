import { useCallback, useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { pkey } from "./components/PrinterSheet";
import type { Printer } from "./types";

const LS_PRINTER = "pfh.printer";

/** Which printer the person prints to. Lives above the pages so the top bar can show and change it. */
export function usePrinterSelection(enabled: boolean, onPrintView = true) {
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers, refetchInterval: onPrintView ? 5000 : 30000, enabled });
  const [sel, setSel] = useState<string>(() => localStorage.getItem(LS_PRINTER) ?? "");
  const list = useMemo(() => printers.data ?? [], [printers.data]);

  useEffect(() => {
    if (!list.length) return;
    const usable = list.filter((p) => p.state !== "no_driver");
    if (usable.some((p) => pkey(p) === sel)) return;
    const pick = usable.find((p) => p.is_default && p.online) ?? usable.find((p) => p.online && p.is_brother) ?? usable.find((p) => p.online) ?? usable[0];
    setSel(pick ? pkey(pick) : "");
  }, [list, sel]);

  const selected = list.find((p) => pkey(p) === sel && p.state !== "no_driver");
  const choose = useCallback((p: Printer) => {
    const k = pkey(p);
    setSel(k);
    localStorage.setItem(LS_PRINTER, k);
  }, []);
  return { list, sel, selected, choose, loading: printers.isLoading };
}
export type PrinterSelection = ReturnType<typeof usePrinterSelection>;
