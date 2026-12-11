import {api, element} from "./transport.js";

const OUTCOME_LABEL = {
  resubmit: "重新送审",
  continue: "可继续使用",
  unverified: "待核",
};

function currentDevice() {
  return element("detector").value;
}

function renderOrder(order) {
  const lines = [];
  lines.push(`工单 ${order.order} · 状态 ${order.interrupted ? "中断" : order.state} · 切面 ${order.head_seq}`);
  if (order.interrupted) lines.push(order.message);
  lines.push(`计数：重新送审 ${order.summary.resubmit} · 可继续 ${order.summary.continue} · 待核 ${order.summary.unverified}`);
  if (order.withdrawn?.length) {
    lines.push(`已撤回前序子单 ${order.withdrawn.length} 个：${order.withdrawn
      .slice(0, 6).map(item => `(${item.x},${item.y}) ${item.sub_order}`).join("、")}${order.withdrawn.length > 6 ? " …" : ""}`);
  }
  for (const outcome of ["resubmit", "continue", "unverified"]) {
    const items = order[outcome] ?? [];
    if (!items.length) continue;
    const sample = items.slice(0, 4).map(item => {
      const base = `(${item.x},${item.y}) 记录${item.record} 班次${item.shift}`;
      if (outcome === "resubmit") {
        return `${base} → 批准 ${item.approval_request}（遮回修订 ${item.evidence.mask_revision}，切面 ${item.used_cut}）`;
      }
      if (outcome === "unverified") return `${base} → ${item.reason}`;
      return `${base} → 修订 ${item.approval_revision ?? "?"}`;
    }).join("；");
    lines.push(`${OUTCOME_LABEL[outcome]}（${items.length}）：${sample}${items.length > 4 ? " …" : ""}`);
  }
  element("trace-result").textContent = lines.join("\n");
}

export function wireTrace(run) {
  element("shift-form").addEventListener("submit", event => {
    event.preventDefault();
    run(async () => {
      const device = currentDevice();
      const body = Object.fromEntries(new FormData(event.currentTarget));
      await api(`detectors/${device}/shifts`, "POST", body);
      element("notice").textContent = `班次 ${body.shift} 的切面已登记`;
    });
  });

  element("usage-form").addEventListener("submit", event => {
    event.preventDefault();
    run(async () => {
      const device = currentDevice();
      const body = Object.fromEntries(new FormData(event.currentTarget));
      const result = await api(`detectors/${device}/usage`, "POST", body);
      element("notice").textContent = `使用记录 ${result.record} 已送达（${result.coordinates.length} 个坐标）`;
    });
  });

  element("trace-form").addEventListener("submit", event => {
    event.preventDefault();
    run(async () => {
      const device = currentDevice();
      const form = Object.fromEntries(new FormData(event.currentTarget));
      const records = form.records.split(",").map(item => item.trim()).filter(Boolean);
      const body = {order: form.order, records, note: "工作面迟到追溯"};
      if (form.withdraw_order.trim()) body.withdraw_order = form.withdraw_order.trim();
      const order = await api(`detectors/${device}/traces`, "POST", body);
      renderOrder(order);
      element("notice").textContent = `追溯工单 ${order.order} 已确认`;
    });
  });

  element("trace-query-form").addEventListener("submit", event => {
    event.preventDefault();
    run(async () => {
      const device = currentDevice();
      const {order} = Object.fromEntries(new FormData(event.currentTarget));
      renderOrder(await api(`detectors/${device}/traces/${encodeURIComponent(order)}`));
    });
  });
}
