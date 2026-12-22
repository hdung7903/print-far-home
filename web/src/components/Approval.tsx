import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Check } from "lucide-react";
import { api } from "../api";
import { timeOfDay } from "../util";
import type { Job } from "../types";
import { Spinner } from "./ui";

/** Approve / reject controls for one pending_approval job (admin). Reject asks for an optional reason inline. */
export function ApprovalActions({ job }: { job: Job }) {
  const qc = useQueryClient();
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const done = () => { qc.invalidateQueries({ queryKey: ["dashboard"] }); qc.invalidateQueries({ queryKey: ["jobs"] }); qc.invalidateQueries({ queryKey: ["pending"] }); };
  const approve = useMutation({
    mutationFn: () => api.approveJob(job.id),
    onSuccess: () => { toast.success("Đã duyệt, lệnh in được gửi tới máy"); done(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const reject = useMutation({
    mutationFn: () => api.rejectJob(job.id, reason.trim()),
    onSuccess: () => { toast.success("Đã từ chối lệnh in"); done(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const busy = approve.isPending || reject.isPending;

  if (rejecting) {
    return (
      <form className="mt-2 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); reject.mutate(); }}>
        <input
          className="input min-w-[180px] flex-1" autoFocus maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)}
          placeholder="Lý do (không bắt buộc)" aria-label="Lý do từ chối"
        />
        <button className="btn-danger" disabled={busy}>{reject.isPending && <Spinner />} Từ chối</button>
        <button type="button" className="btn-quiet" onClick={() => setRejecting(false)} disabled={busy}>Quay lại</button>
      </form>
    );
  }
  return (
    <div className="mt-2 flex gap-2">
      <button className="btn-primary" disabled={busy} onClick={() => approve.mutate()}>
        {approve.isPending ? <Spinner /> : <Check className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />} Duyệt
      </button>
      <button className="btn-ghost" disabled={busy} onClick={() => setRejecting(true)}>Từ chối</button>
    </div>
  );
}

export function pendingMeta(j: Job): string {
  const pages = j.pages_estimate ?? j.pages;
  return [j.person_name ?? "Khách", pages ? `${pages} trang` : null, timeOfDay(j.created_at)].filter(Boolean).join(" · ");
}
