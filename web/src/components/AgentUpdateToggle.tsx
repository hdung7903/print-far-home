import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "../api";
import { Switch } from "./ui";

export default function AgentUpdateToggle() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["agent-update"], queryFn: api.agentUpdateSetting });
  const save = useMutation({
    mutationFn: (enabled: boolean) => api.setAgentAutoUpdate(enabled),
    onSuccess: (r) => { toast.success(r.auto_update ? "Đã bật tự cập nhật agent" : "Đã tắt tự cập nhật agent"); qc.invalidateQueries({ queryKey: ["agent-update"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <section className="card space-y-3 p-5" aria-labelledby="h-agent-update">
      <h2 id="h-agent-update" className="text-lg">Cập nhật agent</h2>
      <p className="text-sm text-pencil">
        Khi bật, máy tính ở nhà chạy agent cũ sẽ tự cập nhật lên bản đi kèm ứng dụng ({q.data?.bundled_version || "chưa rõ"}) khi không có lệnh in. Bạn vẫn có thể bấm “Cập nhật ngay” ở trang Thiết bị.
      </p>
      <div className="flex items-center gap-3 text-sm">
        <Switch checked={q.data?.auto_update ?? true} onChange={(v) => save.mutate(v)} label="Tự cập nhật agent" />
        <span>Tự cập nhật agent</span>
      </div>
    </section>
  );
}
