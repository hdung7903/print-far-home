export type PrinterState = "idle" | "printing" | "stopped" | "no_driver" | "offline" | "unknown";

export type Printer = {
  agent_id: string;
  agent_name: string;
  online: boolean;
  id: string;
  name: string;
  model: string;
  uri: string;
  state: PrinterState;
  message: string;
  is_brother: boolean;
  connection: "usb" | "network" | "other";
  is_default: boolean;
};

export type Agent = {
  id: string;
  name: string;
  hostname: string;
  os: string;
  version: string;
  online: boolean;
  last_seen: number | null;
  created_at: number;
  printers: Printer[];
};

export type PrintOptions = {
  copies: number;
  duplex: string;
  color: string;
  page_ranges: string;
  media: string;
  orientation: string;
  fit_to_page: boolean;
  pages_per_sheet: number;
};

export type JobStatus = "queued" | "sent" | "downloading" | "printing" | "canceling" | "completed" | "failed" | "canceled";

export type Job = {
  id: string;
  kind: "file" | "test";
  filename: string;
  size: number;
  agent_id: string;
  agent_name: string;
  printer_id: string;
  options: PrintOptions;
  status: JobStatus;
  message: string;
  created_at: number;
  updated_at: number;
};

export type Me = {
  ok: boolean;
  max_upload_mb: number;
  office_supported: boolean;
  extensions: string[];
};

export type InstallCommands = { linux: string; docker: string; windows: string };
export type CreateAgentResult = { agent: Agent; token: string; install: InstallCommands };
