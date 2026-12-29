/** Wordmark: a small sheet of ruled paper and the name. */
export default function Wordmark({ className = "" }: { className?: string }) {
  return (
    <span className={`inline-flex items-center gap-2 font-semibold tracking-tight ${className}`}>
      <svg viewBox="0 0 18 22" className="h-[22px] w-[18px] shrink-0" aria-hidden>
        <path d="M1 1h12l4 4v16H1z" fill="rgb(var(--paper))" stroke="rgb(var(--graphite))" strokeWidth="1.5" strokeLinejoin="round" />
        <path d="M4.5 10h9M4.5 13.5h9M4.5 17h6" stroke="rgb(var(--ink))" strokeWidth="1.3" strokeLinecap="round" />
      </svg>
      <span className="max-[359px]:sr-only">Print Far Home</span>
    </span>
  );
}
