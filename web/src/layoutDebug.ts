/** `?debug=layout`: on-device overlay that reports viewport metrics and elements wider than the screen.
 * Used to diagnose iOS Safari layout issues that desktop emulators don't reproduce. Read-only, nothing is sent anywhere. */
export function initLayoutDebug(): void {
  if (new URLSearchParams(location.search).get("debug") !== "layout") return;
  const box = document.createElement("pre");
  box.setAttribute("data-allow-offscreen", "");
  box.style.cssText = "position:fixed;left:4px;right:4px;top:calc(env(safe-area-inset-top) + 4px);z-index:99999;margin:0;padding:6px;" +
    "font:11px/1.35 ui-monospace,monospace;white-space:pre-wrap;word-break:break-all;background:rgba(200,0,0,.92);color:#fff;border-radius:6px;pointer-events:none";
  const probe = document.createElement("div");
  probe.style.cssText = "position:fixed;visibility:hidden;padding-bottom:env(safe-area-inset-bottom);padding-top:env(safe-area-inset-top)";
  const marked = new Set<HTMLElement>();
  const run = () => {
    if (!box.isConnected) document.body.append(box, probe);
    const iw = window.innerWidth;
    const de = document.documentElement;
    marked.forEach((e) => { e.style.removeProperty("outline"); });
    marked.clear();
    // Rects and viewport first, untouched; only scrollWidth needs the clip net lifted.
    const off: HTMLElement[] = [];
    document.querySelectorAll<HTMLElement>("body *").forEach((e) => {
      if (e === box || e === probe) return;
      const r = e.getBoundingClientRect();
      if (r.width > 0 && r.right > iw + 0.5) off.push(e);
    });
    // innermost offenders first: drop elements that contain another offender
    const leaves = off.filter((e) => !off.some((o) => o !== e && e.contains(o)));
    const prev = [de.style.overflowX, document.body.style.overflowX];
    de.style.overflowX = document.body.style.overflowX = "visible";
    const sw = de.scrollWidth;
    [de.style.overflowX, document.body.style.overflowX] = prev;
    leaves.slice(0, 8).forEach((e) => { if (!e.style.outline) { e.style.outline = "2px solid red"; marked.add(e); } });
    const vv = window.visualViewport;
    const ps = getComputedStyle(probe);
    const nav = document.querySelector<HTMLElement>('nav[aria-label="Điều hướng chính"].fixed');
    const nr = nav?.getBoundingClientRect();
    box.textContent = [
      `inner ${iw}x${window.innerHeight} client ${de.clientWidth}x${de.clientHeight} scrollW ${sw}`,
      vv ? `vv ${vv.width.toFixed(1)}x${vv.height.toFixed(1)} scale ${vv.scale.toFixed(3)} off ${vv.offsetLeft.toFixed(1)},${vv.offsetTop.toFixed(1)}` : "vv n/a",
      `safe top ${ps.paddingTop} bottom ${ps.paddingBottom} standalone ${(navigator as { standalone?: boolean }).standalone ?? "?"}`,
      nr ? `bottom nav top ${nr.top.toFixed(0)} bottom ${nr.bottom.toFixed(0)}` : "bottom nav: none",
      `wider than screen (${leaves.length}):`,
      ...leaves.slice(0, 8).map((e) => {
        const r = e.getBoundingClientRect();
        return ` ${e.tagName.toLowerCase()}.${String(e.className).slice(0, 60)} [${r.left.toFixed(0)}..${r.right.toFixed(0)} w${r.width.toFixed(0)}]`;
      }),
      navigator.userAgent.replace(/^Mozilla\/5\.0 /, "").slice(0, 120),
    ].join("\n");
  };
  window.addEventListener("load", run);
  window.addEventListener("resize", run);
  setInterval(run, 3000);
}
