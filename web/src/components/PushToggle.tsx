import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../api";
import { Spinner, Switch } from "./ui";
import { detectPlatform, isStandalone } from "../util";

type State = "loading" | "need-home" | "unsupported" | "denied" | "off" | "on";

function keyBytes(b64: string): Uint8Array<ArrayBuffer> {
  const s = atob(b64.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(b64.length / 4) * 4, "="));
  const out = new Uint8Array(new ArrayBuffer(s.length));
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

const supported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

/** "Thông báo" switch (Web Push). Permission is requested only when the user taps it. */
export default function PushToggle({ what }: { what: string }) {
  const [state, setState] = useState<State>("loading");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    if (detectPlatform() === "ios" && !isStandalone()) return setState("need-home");
    if (!supported()) return setState("unsupported");
    if (Notification.permission === "denied") return setState("denied");
    try {
      const reg = await navigator.serviceWorker.getRegistration();
      const sub = await reg?.pushManager.getSubscription();
      setState(sub && Notification.permission === "granted" ? "on" : "off");
    } catch {
      setState("off");
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const enable = async () => {
    setBusy(true);
    try {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") { setState(perm === "denied" ? "denied" : "off"); return; }
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        const { public_key } = await api.pushKey();
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(public_key) });
      }
      await api.pushSubscribe(sub.toJSON());
      setState("on");
      toast.success("Đã bật thông báo");
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : "Không bật được thông báo");
      void refresh();
    } finally {
      setBusy(false);
    }
  };

  const disable = async () => {
    setBusy(true);
    try {
      const reg = await navigator.serviceWorker.getRegistration();
      const sub = await reg?.pushManager.getSubscription();
      if (sub) {
        await api.pushUnsubscribe(sub.endpoint).catch(() => undefined);
        await sub.unsubscribe();
      }
      setState("off");
      toast.success("Đã tắt thông báo");
    } catch {
      toast.error("Không tắt được thông báo");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="h-push" className="mt-8">
      <div className="flex items-center justify-between gap-2">
        <h2 id="h-push" className="text-lg">Thông báo</h2>
        {state === "on" || state === "off" ? (
          <div className="flex items-center gap-1">
            <span className={state === "on" ? "badge tone-ok" : "badge tone-mute"}>{state === "on" ? "Đang bật" : "Đang tắt"}</span>
            {busy ? <Spinner className="h-4 w-4 text-pencil" /> : <Switch checked={state === "on"} onChange={(v) => void (v ? enable() : disable())} label="Thông báo" />}
          </div>
        ) : state === "loading" ? <Spinner className="h-4 w-4 text-pencil" /> : <span className="badge tone-mute">Đang tắt</span>}
      </div>
      <p className="mt-1 text-sm text-pencil">
        {state === "need-home" ? (
          <>Để nhận thông báo trên iPhone, hãy thêm ứng dụng vào Màn hình chính trước: mở trang này bằng Safari, bấm <strong className="font-medium text-graphite">Chia sẻ</strong>, chọn <strong className="font-medium text-graphite">Thêm vào Màn hình chính</strong>, rồi mở ứng dụng từ biểu tượng và bật lại tại đây. Cần iOS 16.4 trở lên.</>
        ) : state === "unsupported" ? "Thiết bị hoặc trình duyệt này không hỗ trợ thông báo."
          : state === "denied" ? "Thông báo đang bị chặn. Hãy cho phép thông báo cho ứng dụng trong Cài đặt của thiết bị, rồi quay lại đây."
          : `Báo ${what} ngay trên thiết bị này, kể cả khi không mở ứng dụng.`}
      </p>
    </section>
  );
}
