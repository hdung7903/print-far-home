import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, ExternalLink } from "lucide-react";
import { api } from "../api";
import { PageTitle, Seg, Spinner } from "../components/ui";
import { cn, copyText, detectPlatform, isStandalone, relTime } from "../util";
import TelegramConnect from "../components/TelegramConnect";
import PushToggle from "../components/PushToggle";
import type { CreatedToken, Me } from "../types";

function Step({ n, title, children, done }: { n: number; title: string; children: React.ReactNode; done?: boolean }) {
  return (
    <li className="flex gap-3">
      <span className={cn("mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full border text-sm font-medium", done ? "border-ink bg-ink text-on-ink" : "border-rule")} aria-hidden>{n}</span>
      <div className="min-w-0 flex-1 space-y-2 pb-1">
        <h2 className="text-lg">{title}</h2>
        {children}
      </div>
    </li>
  );
}

function Tokens() {
  const qc = useQueryClient();
  const tokens = useQuery({ queryKey: ["me-tokens"], queryFn: api.meTokens });
  const del = useMutation({
    mutationFn: api.deleteMeToken,
    onSuccess: () => { toast.success("Đã thu hồi mã"); qc.invalidateQueries({ queryKey: ["me-tokens"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  if (tokens.isLoading) return <Spinner className="h-4 w-4 text-pencil" />;
  if (!tokens.data?.length) return null;
  return (
    <section aria-labelledby="h-tok" className="mt-8">
      <h2 id="h-tok" className="mb-1 text-lg">Mã đã tạo</h2>
      <p className="mb-2 text-sm text-pencil">Mất điện thoại hoặc không dùng nữa thì thu hồi mã tại đây.</p>
      <ul className="card divide-y divide-rule">
        {tokens.data.map((t) => (
          <li key={t.id} className="flex items-center gap-3 px-3 py-2">
            <div className="min-w-0 flex-1">
              <div className="truncate font-medium">{t.label}</div>
              <div className="text-xs text-pencil">Tạo {relTime(t.created_at)} · {t.last_used_at ? `dùng ${relTime(t.last_used_at)}` : "chưa dùng"}</div>
            </div>
            <button className="btn-danger btn-sm" onClick={() => del.mutate(t.id)} disabled={del.isPending && del.variables === t.id}>Thu hồi</button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function CopyRow({ label, value }: { label: string; value: string }) {
  const copy = async () => (await copyText(value)) ? toast.success(`Đã sao chép ${label.toLowerCase()}`) : toast.error("Không sao chép được. Hãy chọn và sao chép thủ công");
  return (
    <div className="flex min-w-0 items-center gap-2">
      <div className="min-w-0 flex-1">
        <div className="text-xs text-pencil">{label}</div>
        <code className="block truncate text-sm">{value}</code>
      </div>
      <button type="button" className="btn-ghost btn-sm shrink-0" onClick={copy} aria-label={`Sao chép ${label}`}><Copy className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Chép</button>
    </div>
  );
}

/** No iCloud link set by the owner yet: build a personal shortcut on this iPhone (token goes straight into the header). */
function SelfBuild({ token, me }: { token: string | null; me: Me }) {
  // User tokens work on the public print site: bake PUBLIC_URL in, not whatever address this page was opened on.
  const base = (me.role !== "admin" && me.public_url ? me.public_url : location.origin).replace(/\/+$/, "");
  const url = `${base}/api/share`;
  // Admin tokens only work on the admin channel. A MagicDNS name (*.ts.net) only resolves while Tailscale is up,
  // so plain http there fails closed; a raw 100.x address could be carrier NAT when Tailscale is off, so it is not allowed.
  const tailnet = me.role === "admin" && /^http:\/\/[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net(:|\/|$)/.test(base);
  const secure = tailnet || /^https:\/\//.test(base) || /^http:\/\/(localhost|127\.0\.0\.1)(:|$)/.test(base);
  const b = (t: string) => <strong className="font-medium text-graphite">{t}</strong>;
  const ios = detectPlatform() === "ios";
  return (
    <div className="space-y-3">
      <p className="text-sm text-pencil">Chưa có link phím tắt dựng sẵn, bạn tự tạo trên iPhone này mất khoảng 3 phút.</p>
      <p className="rounded bg-warn-soft px-3 py-2 text-sm text-warn-text">Phím tắt này chứa mã của riêng bạn: không chia sẻ phím tắt và không đăng link iCloud của nó cho ai.</p>
      {!secure ? (
        <p className="rounded bg-warn-soft px-3 py-2 text-sm text-warn-text">Địa chỉ máy chủ chưa phải https nên không an toàn để gửi mã qua phím tắt. {me.role === "admin" ? "Mở trang quản trị bằng tên MagicDNS (…ts.net) hoặc https để tạo phím tắt." : "Nhờ chủ máy đặt PUBLIC_URL dạng https://tên-miền."}</p>
      ) : (
        <div className="card space-y-2 p-3">
          <CopyRow label="Địa chỉ" value={url} />
          {token ? <CopyRow label="Giá trị Authorization" value={`Bearer ${token}`} />
            : <p className="text-xs text-warn-text">Tạo mã ở bước 1 trước để có giá trị Authorization. Mỗi lần mở lại trang cần tạo mã mới; mã cũ không dùng thì thu hồi ở danh sách bên dưới.</p>}
        </div>
      )}
      {ios && <a className="btn-ghost" href="shortcuts://create-shortcut">Mở app Phím tắt <ExternalLink className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /></a>}
      <ol className="list-decimal space-y-1.5 pl-5 text-sm text-pencil">
        <li>Mở app {b("Phím tắt")} → {b("+")} → đặt tên {b("In file")}.</li>
        <li>Bấm {b("ⓘ")}: bật {b("Hiển thị trong Bảng chia sẻ")}, phần {b("Nhận")} chỉ chọn {b("Tệp, Hình ảnh, PDF")}.</li>
        <li>Thêm hành động {b("Lấy nội dung của URL")}, dán {b("Địa chỉ")} ở trên. Bấm {b("Hiện thêm")}:
          <ul className="mt-1 list-disc space-y-1 pl-5">
            <li>Phương thức: {b("POST")}</li>
            <li>Tiêu đề: thêm khoá {b("Authorization")}, giá trị dán {b("Giá trị Authorization")} ở trên</li>
            <li>Nội dung yêu cầu: {b("Biểu mẫu")} → thêm trường loại {b("Tệp")}, khoá {b("file")}, giá trị {b("Đầu vào phím tắt")}</li>
          </ul>
        </li>
        <li>Thêm {b("Lấy giá trị từ điển")}: khoá {b("open_url")}.</li>
        <li>Thêm {b("Mở URL")}. Xong.</li>
      </ol>
      <p className="text-sm text-pencil">Muốn in link: {b("Nhân đôi")} phím tắt, đổi tên {b("In link")}, phần {b("Nhận")} chọn {b("URL, Văn bản")}, và đổi trường biểu mẫu thành loại {b("Văn bản")}, khoá {b("text")}.</p>
      <p className="text-xs text-pencil">Phím tắt báo lỗi hoặc không mở gì: mã có thể đã bị thu hồi (ví dụ chủ máy đổi mật khẩu chia sẻ). Tạo mã mới ở bước 1 rồi dán lại vào Tiêu đề. Làm xong thì có thể xoá mã khỏi bộ nhớ tạm bằng cách sao chép một đoạn chữ khác.</p>
      <p className="text-xs text-pencil">Chủ máy có thể dựng sẵn phím tắt rồi dán link iCloud ở Cài đặt, khi đó mọi người chỉ cần bấm cài.</p>
    </div>
  );
}

function IosGuide({ me }: { me: Me }) {
  const qc = useQueryClient();
  const [created, setCreated] = useState<CreatedToken | null>(null);
  const mk = useMutation({
    mutationFn: () => api.createMeToken("iPhone"),
    onSuccess: (t) => { setCreated(t); qc.invalidateQueries({ queryKey: ["me-tokens"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const copy = async () => (await copyText(created!.token)) ? toast.success("Đã sao chép mã") : toast.error("Không sao chép được. Hãy chọn và sao chép thủ công");

  return (
    <>
      <ol className="space-y-6">
        <Step n={1} title="Tạo mã cá nhân" done={!!created}>
          <p className="text-sm text-pencil">Mã này cho phép phím tắt gửi file tới máy in của bạn. Giữ kín như mật khẩu.</p>
          {!created ? (
            <button className="btn-primary" onClick={() => mk.mutate()} disabled={mk.isPending}>{mk.isPending && <Spinner />} Tạo mã cá nhân</button>
          ) : (
            <div className="space-y-2">
              <code className="block break-all rounded border border-rule bg-sunken px-3 py-2 text-sm" data-testid="token">{created.token}</code>
              <div className="flex flex-wrap items-center gap-2">
                <button className="btn-primary" onClick={copy}><Copy className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Sao chép mã</button>
                <span className="text-xs text-warn-text">Mã chỉ hiện một lần. Nếu lỡ mất, tạo mã mới.</span>
              </div>
            </div>
          )}
        </Step>
        <Step n={2} title="Cài phím tắt">
          {me.shortcut_url ? (
            <>
              <p className="text-sm text-pencil">Mở bằng Safari trên iPhone, chọn "Thêm phím tắt". Đây là phím tắt <strong className="font-medium text-graphite">In file</strong> (ảnh, PDF, tệp). {me.shortcut_link_url ? <>Cài thêm phím tắt <strong className="font-medium text-graphite">In link</strong> để in link từ trình duyệt hoặc tin nhắn.</> : <>Muốn in link từ trình duyệt hoặc tin nhắn, nhờ chủ máy gửi thêm phím tắt <strong className="font-medium text-graphite">In link</strong>.</>}</p>
              <div className="flex flex-wrap gap-2">
                <a className="btn-ghost" href={me.shortcut_url} target="_blank" rel="noreferrer">Cài phím tắt In file <ExternalLink className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /></a>
                {me.shortcut_link_url && <a className="btn-ghost" href={me.shortcut_link_url} target="_blank" rel="noreferrer">Cài phím tắt In link <ExternalLink className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /></a>}
              </div>
            </>
          ) : (
            <>
              <SelfBuild token={created?.token ?? null} me={me} />
              {me.shortcut_link_url && (
                <div className="space-y-2">
                  <p className="text-sm text-pencil">Chủ máy đã dựng sẵn phím tắt <strong className="font-medium text-graphite">In link</strong> (in link từ trình duyệt hoặc tin nhắn), cài được luôn:</p>
                  <a className="btn-ghost" href={me.shortcut_link_url} target="_blank" rel="noreferrer">Cài phím tắt In link <ExternalLink className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /></a>
                </div>
              )}
            </>
          )}
        </Step>
        <Step n={3} title={me.shortcut_url ? "Dán mã và dùng thử" : "Dùng thử"}>
          <p className="text-sm text-pencil">
            {me.shortcut_url && <>Khi phím tắt hỏi "Dán mã cá nhân", dán mã vừa sao chép. </>}Mở file hoặc ảnh bất kỳ (Zalo, Messenger, Ảnh, Tệp),
            bấm <strong className="font-medium text-graphite">Chia sẻ</strong> rồi chọn <strong className="font-medium text-graphite">In file</strong> (hoặc <strong className="font-medium text-graphite">In link</strong> cho link). Ảnh HEIC của iPhone in được luôn.
          </p>
        </Step>
      </ol>
      <Tokens />
    </>
  );
}

function AndroidGuide() {
  const standalone = isStandalone();
  return (
    <ol className="space-y-6">
      <Step n={1} title="Thêm vào màn hình chính" done={standalone}>
        {standalone ? (
          <p className="text-sm text-ok-text">Ứng dụng đã được thêm vào màn hình chính.</p>
        ) : (
          <p className="text-sm text-pencil">Mở trang này bằng Chrome, bấm menu <strong className="font-medium text-graphite">⋮</strong> rồi chọn <strong className="font-medium text-graphite">Thêm vào màn hình chính</strong> (hoặc <strong className="font-medium text-graphite">Cài đặt ứng dụng</strong>).</p>
        )}
      </Step>
      <Step n={2} title="Chia sẻ file tới ứng dụng">
        <p className="text-sm text-pencil">Trong Zalo, Messenger, Ảnh hay Tệp, bấm <strong className="font-medium text-graphite">Chia sẻ</strong> rồi chọn <strong className="font-medium text-graphite">In</strong>. File sẽ mở sẵn để xem trước.</p>
      </Step>
      <Step n={3} title="Chưa thấy mục In?">
        <p className="text-sm text-pencil">Mục chia sẻ chỉ xuất hiện sau khi ứng dụng được cài đặt. Hãy mở ứng dụng từ biểu tượng ngoài màn hình chính ít nhất một lần.</p>
      </Step>
    </ol>
  );
}

export default function IphonePage({ me }: { me: Me }) {
  const p = detectPlatform();
  const [tab, setTab] = useState<"ios" | "android">(p === "android" ? "android" : "ios");
  return (
    <div className="mx-auto max-w-xl">
      <PageTitle>{tab === "ios" ? "Thêm vào iPhone" : "Thêm vào màn hình chính"}</PageTitle>
      <p className="mb-4 text-sm text-pencil">In thẳng từ nút Chia sẻ, không cần mở trang web.</p>
      <div className="mb-6 max-w-[260px]">
        <Seg label="Thiết bị" value={tab} onChange={setTab} options={[{ v: "ios", label: "iPhone" }, { v: "android", label: "Android" }]} />
      </div>
      {tab === "ios" ? <IosGuide me={me} /> : <AndroidGuide />}
      <PushToggle what="khi in xong, in lỗi hoặc được duyệt" />
      <TelegramConnect me={me} />
    </div>
  );
}
