import { Printer } from "lucide-react";

export default function Wordmark({ className = "" }: { className?: string }) {
  return (
    <span className={`inline-flex items-center gap-2 font-semibold ${className}`}>
      <Printer className="h-5 w-5" aria-hidden strokeWidth={1.75} />
      Print Far Home
    </span>
  );
}
