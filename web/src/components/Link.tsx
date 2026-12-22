import type { ReactNode } from "react";
import { go, type View } from "../route";

/** Hash link to an app view, styled as inline text link. */
export function Link({ to, children, onClick, className }: { to: View; children: ReactNode; onClick?: () => void; className?: string }) {
  return (
    <a
      href={`#/${to === "jobs" ? "history" : to}`}
      className={className ?? "font-medium underline underline-offset-2"}
      onClick={(e) => { e.preventDefault(); onClick?.(); go(to); }}
    >{children}</a>
  );
}
