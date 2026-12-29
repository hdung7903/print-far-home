import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ExternalLink } from "lucide-react";
import { api } from "../api";
import { Spinner } from "./ui";
import type { Me } from "../types";

/** "Kết nối Telegram" for named people: send files from a Telegram chat straight to the printer. */
export default function TelegramConnect({ me }: { me: Me }) {
  const qc = useQueryClient();
  const fresh = useQuery({ queryKey: ["me"], queryFn: api.me, initialData: me, refetchInterval: 5000 });
  const linked = !!fresh.data.telegram_linked;
  const refresh = () => qc.invalidateQueries({ queryKey: ["me"] });
  const link = useMutation({
    mutationFn: api.telegramLink,
    onSuccess: (r) => { window.open(r.url, "_blank", "noopener"); toast.success("Mở Telegram và bấm Start để hoàn tất"); },
    onError: (e: Error) => toast.error(e.message),
  });
  const unlink = useMutation({
    mutationFn: api.telegramUnlink,
    onSuccess: () => { toast.success("Đã gỡ kết nối Telegram"); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });
  if (!me.telegram_bot || !me.person) return null;
  return (
    <section aria-labelledby="h-tgc" className="mt-8">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="h-tgc" className="text-lg">Gửi file bằng Telegram</h2>
        <span className={linked ? "badge tone-ok" : "badge tone-mute"}>{linked ? "Đã kết nối" : "Chưa kết nối"}</span>
      </div>
      <p className="mb-3 mt-1 text-sm text-pencil">
        {linked
          ? "Gửi file, ảnh hoặc link cho bot, rồi bấm In ngay hoặc Xem trước & tuỳ chọn. Bot nhắn lại khi in xong."
          : "Kết nối một lần, sau đó gửi file hoặc ảnh cho bot là in được, không cần mở trang web."}
      </p>
      {linked ? (
        <button className="btn-ghost" disabled={unlink.isPending} onClick={() => { if (confirm("Gỡ kết nối Telegram của bạn?")) unlink.mutate(); }}>
          {unlink.isPending && <Spinner />} Gỡ kết nối
        </button>
      ) : (
        <button className="btn-primary" disabled={link.isPending} onClick={() => link.mutate()}>
          {link.isPending ? <Spinner /> : <ExternalLink className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />} Kết nối Telegram
        </button>
      )}
      {link.isSuccess && !linked && <p role="status" className="mt-2 text-xs text-pencil">Mã có hiệu lực 10 phút. Nếu Telegram không tự mở, <a className="underline" href={link.data.url} target="_blank" rel="noreferrer">bấm vào đây</a>.</p>}
    </section>
  );
}
