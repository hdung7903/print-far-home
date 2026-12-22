# Contract v2 additions (extends docs/CONTRACT.md — where they conflict, v2 wins)

Primary deployment: the machine with the Brother printer plugged in (Ubuntu/Debian, macOS, Windows) runs the hub
NATIVELY (no Docker required); the hub spawns the built-in local agent itself. Remote agents remain supported.
Docker stays as an optional Linux deployment.

## 1. Hub runs natively on Linux / macOS / Windows
- No Linux-only assumptions in server/. Defaults per OS:
  - DATA_DIR: Linux `/var/lib/pfh` if writable else `~/.local/share/pfh`; macOS `~/Library/Application Support/pfh`; Windows `%LOCALAPPDATA%\pfh\data`.
  - WEB_DIST default: `<repo>/web/dist` if it exists (path relative to server/app/../../web/dist), else `/srv/web/dist`.
  - AGENT_DIST default: `<repo>/dist/agent` if exists else `/srv/agent`.
- soffice discovery: PATH (`soffice`, `libreoffice`), Windows `%ProgramFiles%\LibreOffice\program\soffice.exe` and `%ProgramFiles(x86)%\...`, macOS `/Applications/LibreOffice.app/Contents/MacOS/soffice`. Env `SOFFICE_PATH` overrides.
- Entry point: `python -m app` from server/ (new `server/app/__main__.py`) reading env HOST (default 127.0.0.1), PORT (default 8080), and an optional env file path `PFH_ENV_FILE` (simple KEY=VALUE parser, no dependency) — so services can run it without a shell.
- Built-in agent: when `ENABLE_LOCAL_AGENT` (default true) and `LOCAL_AGENT_MODE=spawn` (default `spawn`; Docker entrypoint sets `external`), the hub at startup generates LOCAL_AGENT_TOKEN (if unset), upserts agent "local", and spawns `sys.executable -m pfh_agent` with env PFH_SERVER=http://127.0.0.1:<PORT>, PFH_TOKEN; restarts it with backoff if it exits; terminates it on shutdown. Agent stdout/stderr go to hub log with prefix `[agent]`. If `pfh_agent` isn't importable, log a warning and continue.

## 2. Printer capabilities (agent -> hub `printers` entries, and web `Printer`)
```ts
type Capabilities = {
  duplex: boolean | null;      // null = unknown
  color: boolean | null;
  media: string[];             // subset of ["A4","A5","A6","B5","Letter","Legal","Executive"] supported; [] = unknown
  trays: { id: string; name: string }[];   // [] = unknown/only auto
  quality: ("draft" | "normal" | "high")[]; // [] = unknown
};
Printer.capabilities: Capabilities   // always present (defaults: nulls / empty arrays)
```
CUPS: from `lpoptions -p Q -l` (Duplex / sides, ColorModel / print-color-mode, PageSize, InputSlot, Resolution / print-quality / BRResolution etc.).
Windows: `win32print.DeviceCapabilities` (DC_DUPLEX, DC_COLORDEVICE, DC_PAPERNAMES, DC_BINNAMES).

## 3. PrintOptions v2
```ts
type PrintOptions = {
  copies: number;                 // 1-99
  collate: boolean;               // default true
  duplex: "one-sided" | "two-sided-long-edge" | "two-sided-short-edge";
  color: "auto" | "monochrome" | "color";
  media: "A4" | "A5" | "A6" | "B5" | "Letter" | "Legal" | "Executive";
  orientation: "auto" | "portrait" | "landscape";
  page_ranges: string;            // "" or "1-3,5"
  page_set: "all" | "odd" | "even";
  reverse: boolean;               // print last page first
  pages_per_sheet: 1 | 2 | 4 | 6 | 9 | 16;
  scaling: "fit" | "actual" | "fill" | "custom";   // default "fit"
  scale_percent: number;          // 10-400, used when scaling=custom (default 100)
  quality: "draft" | "normal" | "high";            // default normal
  tray: string;                   // "" = auto, else Capabilities.trays[].id
  fit_to_page?: boolean;          // DEPRECATED: hub maps false -> scaling "actual" when scaling absent
};
```
Hub validates every field (enums, ranges) and stores normalized options. If the chosen printer reports `duplex:false` and duplex != one-sided -> 400 "Máy in này không hỗ trợ in 2 mặt". Same for color:false + color=color.

CUPS mapping (lp): `-n copies`, `-o collate=true|false`, `-o sides=…`, `-o print-color-mode=…` (+ `-o ColorModel=Gray` when monochrome for Brother PPDs), `-o media=…`, `-o orientation-requested=3|4` (auto -> omit), `-o page-ranges=…`, `-o page-set=odd|even`, `-o outputorder=reverse`, `-o number-up=N`, scaling: fit -> `-o fit-to-page` + `-o print-scaling=fit`, actual -> `-o print-scaling=none`, fill -> `-o print-scaling=fill`, custom -> `-o scaling=<pct>`? (use `-o natural-scaling=<pct>` for PDFs), quality -> `-o print-quality=3|4|5`, tray -> `-o InputSlot=<id>`.
Windows (SumatraPDF -print-settings, comma separated): `<n>x`, `simplex|duplexlong|duplexshort`, `color|monochrome`, `paper=<A4…>`, `portrait|landscape`, page ranges, `odd|even`, `fit|noscale|shrink`, `bin=<tray id>`; reverse/collate/n-up/quality/custom scale unsupported on Windows -> hub pre-processes the PDF instead (see 4) so every backend gets the same result.

## 4. Hub-side PDF pre-processing (so all OSes behave the same)
Applied with `pypdf` before handing the PDF to the agent, ONLY for things the agent can't do natively:
- `reverse` -> reorder pages; `page_set` odd/even and `page_ranges` -> select pages (then agent gets no range/page-set option);
- `pages_per_sheet` > 1 -> n-up imposition onto target media size (pypdf transformations);
- `scaling` custom -> scale page content to percent on target media; orientation forced -> rotate pages so they match.
The hub sends the agent a field `preprocessed: string[]` listing which options were already applied (agent must skip them). Simplest robust rule: hub ALWAYS applies page selection (ranges/page_set/reverse) and n-up and custom scaling itself; agents only apply copies, collate, duplex, color, media, orientation, fit/actual/fill, quality, tray. Whenever the hub rotates or lays out content for a forced (non-auto) orientation (n-up, or `scaling=custom`), `"orientation"` is included in `preprocessed` and the agent must not rotate again.

## 5. Two-step upload with preview
- `POST /api/uploads` multipart: `file`, optional `single_page_sheets` ("true"/"false", Excel/Calc: each sheet on one page), `paper_hint` ignored. Converts to PDF immediately (LibreOffice / Pillow / pass-through PDF). -> `{upload: Upload}`. Body cap = MAX_UPLOAD_MB (upload guard: this path gets the big cap; POST /api/jobs is now small JSON).
- `type Upload = { id; filename; size; source_type: "pdf"|"image"|"office"|"text"; pages: number; first_page_orientation: "portrait"|"landscape"; created_at; expires_at }` — uploads expire after 24 h.
- `GET /api/uploads/{id}` -> `{upload}`; `GET /api/uploads/{id}/pdf` -> application/pdf (inline); `GET /api/uploads/{id}/pages/{n}.png?w=320` (n 1-based, w 80..1200) -> PNG rendered with `pypdfium2`, cached on disk; `DELETE /api/uploads/{id}`.
- `POST /api/jobs` JSON `{upload_id, agent_id, printer_id, options: PrintOptions}` -> `{job}`. Copies the (pre-processed) PDF into jobs dir; the upload stays reusable until it expires. Multipart POST /api/jobs is removed.
- Job gains `pages: number` (pages after pre-processing, per copy).

## 6. Diagnostics
- `POST /api/agents/{id}/diagnose` -> `{report: Report}`; hub sends WS `{"type":"diagnose","request_id"}` and waits up to 60 s for `{"type":"diagnostics","request_id","report":{...}}`. 409 "Máy tính đang offline" if offline, 504 on timeout. For agent "local" the hub also appends hub checks (LibreOffice found + version, pypdfium2/pypdf import, DATA_DIR writable, free disk space).
```ts
type CheckStatus = "ok" | "warn" | "fail" | "info";
type Check = { id: string; title: string; status: CheckStatus; detail: string; fix?: string; printer_id?: string };
type UsbDevice = { vendor_id: string; product_id: string; manufacturer: string; product: string; serial: string;
                   port: string;            // human readable physical location, e.g. "Bus 001 cổng 1-2", "Port_#0002.Hub_#0001", "Location 0x14200000"
                   speed: string; is_printer_class: boolean;
                   queue: string | null;    // CUPS queue / Windows printer bound to THIS device (matched by serial/port), null if none
                   driver: string | null;   // driver of that queue (PPD make-and-model / Windows DriverName)
                   driver_matches_model: boolean | null };
type Report = { generated_at: number; agent_version: string;
                os: { system: "linux"|"darwin"|"windows"; release: string; version: string; arch: string; distro?: string };
                devices: UsbDevice[]; checks: Check[]; hub_checks?: Check[] };
```
Standard check ids (agent emits what applies to its OS, titles/detail/fix in Vietnamese):
`os`, `usb_scan` (could we enumerate USB at all), `brother_usb_present`, `usb_printer_interface`, `usb_conflict` (Linux: usblp bound / ipp-usb holding device; Windows: device with error code in PnP), `spooler_running` (cupsd / Windows Spooler / macOS cupsd), `backend_sees_device` (lpinfo usb lists it), `queue_exists`, `queue_uri_matches` (queue URI serial/port == the plugged device), `driver_installed`, `driver_matches_model`, `driver_is_generic` (warn for generic brlaser/IPP class driver), `queue_enabled`, `queue_accepting`, `printer_state` (printer-state-reasons: media-empty, toner-low, door-open, jam, offline…), `duplex_unit`, `permissions` (Linux: can run lpadmin / in lpadmin group; Windows: admin not required), `test_render` (optional: generate a tiny PDF and run it through `cupsfilter` / no-op on Windows).

Detection sources:
- Linux: `/sys/bus/usb/devices/*/{idVendor,idProduct,manufacturer,product,serial,speed,busnum,devpath}` + interface class 07 under `*:*/bInterfaceClass`, driver link (`usblp`, `ipp-usb` via `systemctl is-active ipp-usb`), `lsusb` fallback; CUPS via lpinfo/lpstat/lpoptions; `/etc/os-release` for distro.
- macOS: `system_profiler SPUSBDataType -json` (vendor_id contains 0x04f9, location_id, serial_num), CUPS same as Linux (`lpinfo` may need admin: report `permissions` warn).
- Windows: PowerShell `Get-CimInstance Win32_PnPEntity | ? { $_.PNPDeviceID -like 'USB\VID_04F9*' }` (Status, ConfigManagerErrorCode, Name), `Get-PnpDeviceProperty` DEVPKEY_Device_LocationInfo for port, `Get-Printer` / `Get-PrinterPort` / `Get-PrinterDriver` (or win32print) to bind printer <-> USB00x port <-> device, `Get-Service Spooler`. Use `powershell -NoProfile -NonInteractive -Command ... | ConvertTo-Json` via subprocess with timeout; tolerate failures (emit check with status warn + detail).

## Hub hardening (security pass)
- Login: failed attempts are serialized by a global semaphore held through the failure delay; a wait over 20 s -> 429 "Máy chủ đang bận, thử lại sau". Locked public IPs still get 429 without a password check.
- Previews: `w` (80..1200) snaps up to {160,240,320,480,800,1200}; bitmaps are capped at 20 MP; pages with aspect > 50:1 return a placeholder PNG; max 200 cached PNGs per upload.
- Upload storage: MAX_UPLOAD_STORAGE_MB (2048) total; oldest uploads are evicted first; a single file over the cap -> 413.
- PDF inspect/build/render run in a killable spawn process pool (60 s timeout -> 400 "Tệp PDF quá phức tạp hoặc bị lỗi"); soffice 180 s. `PFH_INPROCESS_PDF=1` runs in threads (tests only).
- APP_PASSWORD / SECRET_KEY / LOCAL_AGENT_TOKEN are removed from os.environ after config reads them; soffice and hub checks use `safe_env()` (allow-list).
