import type { Capabilities } from "../types";

function Tri({ label, v }: { label: string; v: boolean | null }) {
  return <span>{label}: {v === null ? "không rõ" : v ? "có" : "không"}</span>;
}

export function CapsSummary({ caps }: { caps?: Capabilities }) {
  if (!caps) return null;
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-pencil">
      <Tri label="2 mặt" v={caps.duplex} />
      <Tri label="Màu" v={caps.color} />
      <span>Khổ giấy: {caps.media.length ? caps.media.join(", ") : "không rõ"}</span>
      <span>Khay: {caps.trays.length ? caps.trays.map((t) => t.name).join(", ") : "Tự động"}</span>
    </div>
  );
}
