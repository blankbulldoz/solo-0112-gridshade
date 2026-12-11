import {api, element} from "./transport.js";

const labels = {flush: "刷段", compact: "压实", queued: "排队", running: "进行中", done: "完成", failed: "失败"};

export function watchVolume(run) {
  const refresh = async () => {
    try {
      const status = await api("volume");
      const job = status.maintenance;
      element("connection").textContent = status.write_blocked ? "写入暂停" : "卷在线";
      element("connection").dataset.live = String(!status.write_blocked);
      element("volume").textContent = `可见序号 ${status.seq} · 检查点 ${status.checkpoint} · 日志代 ${status.generation} · ${status.runs} 个不可变段 · 启动重放 ${status.recovery.replayed} 笔 · 裁尾 ${status.recovery.trimmed_bytes} 字节`;
      element("job").textContent = job ? `${labels[job.kind]}${labels[job.state]}${job.elapsed_ms == null ? "" : ` · ${job.elapsed_ms} 毫秒`}` : "暂无维护任务";
    } catch {
      element("connection").textContent = "卷未连接";
      element("connection").dataset.live = "false";
    }
  };
  for (const kind of ["flush", "compact"]) element(kind).addEventListener("click", () => run(async () => {
    await api("maintenance", "POST", {kind});
    await refresh();
  }));
  refresh();
  setInterval(refresh, 1800);
}
