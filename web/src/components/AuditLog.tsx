import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { api } from "../api";
import { Empty, Spinner } from "./ui";
import { relTime } from "../util";

export const ACTION_LABELS: Record<string, string> = {
  login: "Đăng nhập quản trị",
  login_fail: "Đăng nhập sai",
  share_password_set: "Đổi mật khẩu chia sẻ",
  share_password_clear: "Tắt mật khẩu chia sẻ",
  users_revoke: "Đăng xuất mọi người dùng",
  invite_create: "Tạo link mời",
  invite_revoke: "Thu hồi link mời",
  person_create: "Thêm người dùng",
  person_update: "Sửa người dùng",
  person_delete: "Xóa người dùng",
  person_sessions_revoke: "Thu hồi phiên của người dùng",
  policy_update: "Đổi chính sách in",
  telegram_update: "Đổi cấu hình Telegram",
  telegram_link: "Kết nối Telegram",
  telegram_unlink: "Gỡ Telegram",
  agent_create: "Tạo máy",
  agent_pair_approve: "Duyệt ghép nối máy",
  agent_pair_reject: "Từ chối ghép nối máy",
  agent_delete: "Xóa máy",
  job_approve: "Duyệt lệnh in",
  job_reject: "Từ chối lệnh in",
  token_create: "Tạo mã cá nhân",
  token_revoke: "Thu hồi mã cá nhân",
  backup_restore: "Khôi phục sao lưu",
};

const label = (a: string) => ACTION_LABELS[a] ?? a;
const actorLabel = (a: string) => (a === "admin" ? "Quản trị" : a.startsWith("ip:") ? `Địa chỉ ${a.slice(3)}` : a.startsWith("p:") ? "Người dùng" : a === "guest" ? "Khách" : a);
const PAGE = 50;

export default function AuditLog() {
  const [action, setAction] = useState("");
  const q = useInfiniteQuery({
    queryKey: ["audit", action],
    queryFn: ({ pageParam }) => api.audit({ limit: PAGE, before: pageParam, action: action || undefined }),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1].id : undefined),
  });
  const rows = q.data?.pages.flat() ?? [];
  return (
    <section className="card space-y-4 p-5" aria-labelledby="h-audit">
      <h2 id="h-audit" className="text-lg">Nhật ký thao tác</h2>
      <p className="text-sm text-pencil">Ai đã làm gì trên trang quản trị. Không ghi mật khẩu hay token. Giữ 180 ngày.</p>
      <div>
        <label htmlFor="audit-filter" className="label">Lọc theo loại</label>
        <select id="audit-filter" className="input max-w-[320px]" value={action} onChange={(e) => setAction(e.target.value)}>
          <option value="">Tất cả</option>
          {Object.entries(ACTION_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      {q.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
      {q.isError && <p role="alert" className="text-sm text-err">{(q.error as Error).message}</p>}
      {q.data && rows.length === 0 && <Empty title="Chưa có thao tác nào" />}
      {rows.length > 0 && (
        <ul className="divide-y divide-rule rounded border border-rule">
          {rows.map((r) => (
            <li key={r.id} className="px-3 py-2">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                <span className={r.action === "login_fail" ? "font-medium text-err" : "font-medium"}>{label(r.action)}</span>
                <time className="text-xs tabular-nums text-pencil" dateTime={new Date(r.ts * 1000).toISOString()} title={new Date(r.ts * 1000).toLocaleString("vi-VN")}>{relTime(r.ts)}</time>
              </div>
              <div className="break-words text-xs text-pencil">
                {actorLabel(r.actor)}{r.target ? ` · ${r.target}` : ""}{r.detail ? ` · ${r.detail}` : ""}
              </div>
            </li>
          ))}
        </ul>
      )}
      {q.hasNextPage && (
        <button className="btn-ghost" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>{q.isFetchingNextPage && <Spinner />} Tải thêm</button>
      )}
    </section>
  );
}
