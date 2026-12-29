import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Check, Dices } from "lucide-react";
import { api } from "../api";
import type { Report, SetupStatus } from "../types";
import DiagnosticsView from "../components/DiagnosticsView";
import Wordmark from "../components/Wordmark";
import { Spinner } from "../components/ui";
import { cn, randomPassword, SHORTCUT_RE } from "../util";
import { go } from "../route";

const STEPS = ["Máy in", "In thử", "Chia sẻ", "iPhone", "Xong"];

function Line({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return (
    <li className="flex items-start gap-2 text-sm">
      <span className={cn("mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border", ok ? "border-ok bg-ok text-on-ink" : "border-rule")} aria-hidden>
        {ok && <Check className="h-3 w-3" strokeWidth={2.5} />}
      </span>
      <span className={ok ? "" : "text-pencil"}>{children}</span>
    </li>
  );
}

export default function SetupWizard({ status: initial, onLeave, onDone }: { status: SetupStatus; onLeave: () => void; onDone: () => void }) {
  const qc = useQueryClient();
  const [step, setStep] = useState(0);
  const live = useQuery({ queryKey: ["setup"], queryFn: api.setupStatus, refetchInterval: 4000, initialData: initial });
  const st = live.data;
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers, refetchInterval: 5000 });
  const first = printers.data?.find((p) => p.state !== "no_driver");
  const [report, setReport] = useState<Report | null>(null);
  const [pw, setPw] = useState("");
  const [sc, setSc] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["setup"] });

  const test = useMutation({
    mutationFn: () => api.testPrint(first!.agent_id, first!.id),
    onSuccess: () => { toast.success("Đã gửi trang in thử. Lấy giấy ở máy in nhé."); setTimeout(refresh, 4000); },
    onError: (e: Error) => toast.error(e.message),
  });
  const diag = useMutation({
    mutationFn: () => api.diagnose(first!.agent_id),
    onSuccess: setReport,
    onError: (e: Error) => toast.error(e.message),
  });
  const share = useMutation({
    mutationFn: () => api.setSharePassword(pw),
    onSuccess: () => { toast.success("Đã bật chia sẻ in"); setPw(""); refresh(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const shortcut = useMutation({
    mutationFn: () => api.setShortcutUrl(sc.trim()),
    onSuccess: () => { toast.success("Đã lưu link phím tắt"); setSc(""); refresh(); qc.invalidateQueries({ queryKey: ["me"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const done = useMutation({
    mutationFn: api.setupDone,
    onSuccess: () => { toast.success("Đã hoàn tất thiết lập"); onDone(); },
    onError: (e: Error) => toast.error(e.message),
  });

  const scBad = sc.trim() !== "" && !SHORTCUT_RE.test(sc.trim());
  const next = () => setStep((s) => Math.min(STEPS.length - 1, s + 1));
  const last = step === STEPS.length - 1;

  return (
    <div className="mx-auto flex min-h-[100dvh] max-w-xl flex-col px-4 pb-6 pt-[max(1rem,env(safe-area-inset-top))]">
      <header className="flex items-center justify-between py-2">
        <Wordmark className="text-lg" />
        <button className="btn-quiet btn-sm text-pencil" onClick={onLeave}>Để sau</button>
      </header>

      <div className="mt-2">
        <p className="text-xs text-pencil" aria-live="polite">Bước {step + 1}/{STEPS.length}</p>
        <ol className="mt-1 flex gap-1" aria-label="Các bước thiết lập">
          {STEPS.map((s, i) => (
            <li key={s} className="flex-1" aria-current={i === step ? "step" : undefined}>
              <div className={cn("h-1 rounded-full", i <= step ? "bg-ink" : "bg-rule")} />
              <span className={cn("mt-1 block truncate text-xs", i === step ? "font-medium" : "text-pencil")}>{s}</span>
            </li>
          ))}
        </ol>
      </div>

      <main className="flex-1 py-6">
        {step === 0 && (
          <section aria-labelledby="w-h" className="space-y-4">
            <h1 id="w-h" className="text-xl">Kết nối máy in</h1>
            <p className="text-sm text-pencil">Máy in ở nhà được nối qua một máy tính chạy agent. Cắm máy in vào máy tính đó, rồi ghép nối với trang này.</p>
            <ul className="space-y-2">
              <Line ok={st.agents_online > 0}>{st.agents_online > 0 ? `${st.agents_online} máy tính đang trực tuyến` : "Chưa có máy tính nào trực tuyến"}</Line>
              <Line ok={st.printers > 0}>{st.printers > 0 ? `${st.printers} máy in được phát hiện${st.brother_printers ? `, ${st.brother_printers} máy Brother` : ""}` : "Chưa phát hiện máy in"}</Line>
            </ul>
            <button className="btn-ghost" onClick={() => { onLeave(); go("devices"); }}>Ghép nối máy ở nhà</button>
            <p className="text-xs text-pencil">Mở trang Thiết bị để lấy lệnh cài agent. Quay lại thiết lập bằng nút ở đầu trang bất cứ lúc nào.</p>
          </section>
        )}

        {step === 1 && (
          <section aria-labelledby="w-h" className="space-y-4">
            <h1 id="w-h" className="text-xl">Chẩn đoán và in thử</h1>
            <p className="text-sm text-pencil">Kiểm tra kết nối USB, driver rồi in một trang thử để chắc chắn máy in hoạt động.</p>
            {!first ? (
              <p className="rounded bg-warn-soft px-3 py-2 text-sm text-warn-text">Chưa có máy in dùng được. Quay lại bước 1 hoặc bỏ qua bước này.</p>
            ) : (
              <>
                <p className="text-sm">Máy in: <strong className="font-medium">{first.name}</strong></p>
                <div className="flex flex-wrap gap-2">
                  <button className="btn-ghost" disabled={diag.isPending || !first.online} onClick={() => diag.mutate()}>{diag.isPending && <Spinner />} Chẩn đoán</button>
                  <button className="btn-primary" disabled={test.isPending} onClick={() => test.mutate()}>{test.isPending && <Spinner />} In thử</button>
                </div>
                <ul className="space-y-2"><Line ok={st.test_print_ok}>{st.test_print_ok ? "In thử thành công" : "Chưa in thử thành công"}</Line></ul>
                {diag.isPending && <p role="status" className="text-sm text-pencil">Đang chẩn đoán, có thể mất tới 60 giây...</p>}
                {report && <DiagnosticsView report={report} />}
              </>
            )}
          </section>
        )}

        {step === 2 && (
          <section aria-labelledby="w-h" className="space-y-4">
            <h1 id="w-h" className="text-xl">Chia sẻ cho người nhà</h1>
            <p className="text-sm text-pencil">Đặt mật khẩu để người khác mở link công khai và in. Họ chỉ thấy lệnh in của chính mình.</p>
            <ul className="space-y-2">
              <Line ok={st.share_enabled}>{st.share_enabled ? "Đã bật chia sẻ in" : "Chưa bật chia sẻ"}</Line>
              {st.public_url && <Line ok={st.public_url_https}>{st.public_url_https ? `Link công khai dùng HTTPS: ${st.public_url}` : `Link công khai chưa dùng HTTPS: ${st.public_url}`}</Line>}
              {!st.public_url && <Line ok={false}>Chưa đặt PUBLIC_URL trong file .env</Line>}
            </ul>
            <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (pw.length >= 8) share.mutate(); }}>
              <label htmlFor="w-pw" className="label">{st.share_enabled ? "Đổi mật khẩu chia sẻ" : "Mật khẩu chia sẻ"} (tối thiểu 8 ký tự)</label>
              <div className="flex gap-2">
                <input id="w-pw" className="input min-w-0 flex-1 font-mono" value={pw} autoComplete="off" onChange={(e) => setPw(e.target.value)} />
                <button type="button" className="btn-ghost shrink-0" onClick={() => setPw(randomPassword())}><Dices className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Tạo</button>
              </div>
              <button className="btn-primary" disabled={pw.length < 8 || share.isPending}>{share.isPending && <Spinner />} {st.share_enabled ? "Đổi mật khẩu" : "Bật chia sẻ"}</button>
            </form>
          </section>
        )}

        {step === 3 && (
          <section aria-labelledby="w-h" className="space-y-4">
            <h1 id="w-h" className="text-xl">Phím tắt cho iPhone</h1>
            <p className="text-sm text-pencil">
              Tạo hai phím tắt "In file" và "In link" một lần theo hướng dẫn trong <code>docs/ios-shortcut.md</code>, rồi dán link iCloud của "In file" vào đây.
              Bỏ qua nếu không ai dùng iPhone.
            </p>
            <ul className="space-y-2"><Line ok={st.shortcut_url_set}>{st.shortcut_url_set ? "Đã có link phím tắt" : "Chưa có link phím tắt"}</Line></ul>
            <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); if (sc.trim() && !scBad) shortcut.mutate(); }}>
              <label htmlFor="w-sc" className="label">Link iCloud của phím tắt</label>
              <input id="w-sc" className={cn("input", scBad && "!border-err")} placeholder="https://www.icloud.com/shortcuts/..." value={sc} inputMode="url" autoCapitalize="off" spellCheck={false} onChange={(e) => setSc(e.target.value)} aria-invalid={scBad} />
              {scBad && <p role="alert" className="text-xs text-err">Link phải có dạng https://www.icloud.com/shortcuts/&lt;mã&gt;</p>}
              <button className="btn-primary" disabled={!sc.trim() || scBad || shortcut.isPending}>{shortcut.isPending && <Spinner />} Lưu link</button>
            </form>
          </section>
        )}

        {step === 4 && (
          <section aria-labelledby="w-h" className="space-y-4">
            <h1 id="w-h" className="text-xl">Xong</h1>
            <p className="text-sm text-pencil">Tóm tắt thiết lập. Mục chưa xong vẫn làm lại được ở trang Thiết bị và Cài đặt.</p>
            <ul className="space-y-2">
              <Line ok={st.printers > 0}>Máy in</Line>
              <Line ok={st.test_print_ok}>In thử</Line>
              <Line ok={st.share_enabled}>Chia sẻ in</Line>
              <Line ok={st.shortcut_url_set}>Phím tắt iPhone</Line>
            </ul>
          </section>
        )}
      </main>

      <footer className="flex items-center gap-2 border-t border-rule pt-4">
        <button className="btn-quiet" onClick={() => setStep((s) => Math.max(0, s - 1))} disabled={step === 0}>Quay lại</button>
        <span className="flex-1" />
        {last ? (
          <button className="btn-primary" disabled={done.isPending} onClick={() => done.mutate()}>{done.isPending && <Spinner />} Hoàn tất</button>
        ) : (
          <>
            <button className="btn-quiet" onClick={next}>Bỏ qua</button>
            <button className="btn-primary" onClick={next}>Tiếp</button>
          </>
        )}
      </footer>
    </div>
  );
}
