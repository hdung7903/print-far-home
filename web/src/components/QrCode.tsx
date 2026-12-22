import { useMemo } from "react";
import qrcode from "qrcode-generator";

/** Client-side QR as inline SVG (always black on white so phone cameras read it in dark mode too). */
export default function QrCode({ value, size = 184 }: { value: string; size?: number }) {
  const { path, n } = useMemo(() => {
    const q = qrcode(0, "M");
    q.addData(value);
    q.make();
    const n = q.getModuleCount();
    let d = "";
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (q.isDark(y, x)) d += `M${x} ${y}h1v1h-1z`;
    return { path: d, n };
  }, [value]);
  return (
    <svg
      role="img" aria-label="Mã QR của link mời" width={size} height={size} viewBox={`-3 -3 ${n + 6} ${n + 6}`}
      shapeRendering="crispEdges" className="rounded border border-line bg-white"
    >
      <path d={path} fill="#000" />
    </svg>
  );
}
