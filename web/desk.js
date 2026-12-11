import {api, element} from "./transport.js";
import {paint} from "./canvas.js";
import {watchVolume} from "./volume.js";

let pin = null;
let devices = [];
let observed = null;
let approved = null;
const picker = element("detector");
const edit = element("edit-form");
const current = () => devices.find(item => item.device === picker.value);
let busy = false;

async function run(action) {
  if (busy) return;
  busy = true;
  try {
    element("notice").textContent = "";
    await action();
  } catch (error) {
    element("notice").textContent = error.message;
  } finally {
    busy = false;
    element("pin").disabled = Boolean(pin) || !current();
    element("release").disabled = !pin;
    element("commit").disabled = Boolean(pin) || observed?.device.device !== picker.value;
    element("demo").disabled = Boolean(pin);
    element("approve").disabled = !current() || Boolean(pin) || !observed || observed.device.device !== picker.value;
    element("enable-last").disabled = !approved || !current() || approved.device !== picker.value;
  }
}

function selectPoint(x, y, point) {
  edit.elements.x.value = x;
  edit.elements.y.value = y;
  const sources = point ? Object.entries(point.layers).map(([layer, mark]) => `${layer === "bench" ? "台架" : "出厂"} · ${mark.action === "pass" ? "放行" : "遮点"} · ${mark.reason}`) : ["无标记"];
  element("point-info").textContent = `(${x}, ${y})　${sources.join(" / ")}`;
}

function resetWindow() {
  const device = current();
  if (!device) return;
  element("wx").value = element("wy").value = 0;
  element("ww").value = Math.min(device.width, 18);
  element("wh").value = Math.min(device.height, 12);
}

async function readWindow() {
  const device = picker.value;
  if (!device) {
    observed = null;
    element("cut").textContent = "请登记探测器或载入示例";
    element("counts").textContent = "";
    paint(null, selectPoint);
    return;
  }
  const query = new URLSearchParams({x: element("wx").value, y: element("wy").value, w: element("ww").value, h: element("wh").value});
  if (pin) query.set("pin", pin.token);
  observed = await api(`detectors/${device}/window?${query}`);
  element("scope-title").textContent = observed.device.label;
  element("cut").textContent = `${pin ? "固定切面" : "现行读取"} ${observed.seq} · 修订 ${observed.device.revision}`;
  paint(observed, selectPoint);
  element("point-info").textContent = "选择网格上的坐标查看来源。";
}

async function refreshDevices(wanted = picker.value) {
  const previous = picker.value;
  const suffix = pin ? `?${new URLSearchParams({pin: pin.token})}` : "";
  ({devices} = await api(`detectors${suffix}`));
  picker.replaceChildren(...devices.map(item => new Option(`${item.label} · ${item.width}×${item.height}`, item.device)));
  if (devices.some(item => item.device === wanted)) picker.value = wanted;
  if (picker.value !== previous) resetWindow();
  await readWindow();
}

picker.addEventListener("change", () => run(async () => { resetWindow(); await readWindow(); }));
function form(id, submit) {
  element(id).addEventListener("submit", event => {
    event.preventDefault();
    run(() => submit(Object.fromEntries(new FormData(event.currentTarget))));
  });
}
form("window-form", readWindow);
form("register-form", async body => {
  body.width = Number(body.width);
  body.height = Number(body.height);
  await api("detectors", "POST", body);
  if (!pin) await refreshDevices(body.device);
  element("notice").textContent = "探测器已登记";
});
form("edit-form", async body => {
  if (!observed || pin || observed.device.device !== picker.value) return;
  const request = `web-${crypto.randomUUID()}`;
  element("receipt-form").elements.request.value = request;
  const response = await api(`detectors/${picker.value}/edits`, "POST", {
    request, expected: observed.device.revision, edits: [{...body, x: Number(body.x), y: Number(body.y)}],
  });
  await readWindow();
  element("notice").textContent = `修订 ${response.revision} 已确认 · ${request}`;
});
form("receipt-form", async body => {
  if (!current()) return;
  const receipt = await api(`detectors/${picker.value}/receipts/${encodeURIComponent(body.request)}`);
  element("receipt").textContent = `修订 ${receipt.revision} · 序号 ${receipt.seq} · ${receipt.changes} 个坐标改动`;
});
element("pin").addEventListener("click", () => run(async () => { pin = await api("pins", "POST", {}); await refreshDevices(); }));
element("release").addEventListener("click", () => run(async () => {
  try { await api(`pins/${pin.token}`, "DELETE"); } catch (error) { if (error.code !== "pin_missing") throw error; }
  pin = null;
  await refreshDevices();
}));

function describeFrozen(frozen) {
  const parts = [`启用代号 ${frozen.generation}`, `批准 ${frozen.approval}`, `切面 ${frozen.snapshot_seq}`, `修订 ${frozen.revision}`,
    `遮点 ${frozen.counts.masked}`, `显式放行 ${frozen.counts.explicit_pass}`, `无标记 ${frozen.counts.unmarked}`];
  return parts.join(" · ");
}

async function enabledGeneration(device) {
  try {
    return {generation: (await api(`detectors/${device}/enablement`)).generation};
  } catch (error) {
    if (error.code === "not_enabled") return {generation: 0};
    throw error;
  }
}

element("approve").addEventListener("click", () => run(async () => {
  if (!observed || !current()) return;
  const request = element("approval-request").value.trim() || `approval-${crypto.randomUUID()}`;
  element("approval-request").value = request;
  approved = await api(`detectors/${picker.value}/approvals`, "POST", {
    request, expected: observed.device.revision,
    window: {x: Number(element("wx").value), y: Number(element("wy").value), w: Number(element("ww").value), h: Number(element("wh").value)},
  });
  element("approval-log").textContent = `已批准 ${approved.request} · 切面 ${approved.snapshot_seq} · 修订 ${approved.revision} · 遮点 ${approved.counts.masked} · 显式放行 ${approved.counts.explicit_pass}`;
  element("notice").textContent = `批准 ${approved.request} 已确认，可稍后启用`;
}));

element("enable-last").addEventListener("click", () => run(async () => {
  if (!approved) return;
  const request = element("enable-request").value.trim() || `enable-${crypto.randomUUID()}`;
  element("enable-request").value = request;
  const {generation} = await enabledGeneration(picker.value);
  const enabled = await api(`detectors/${picker.value}/enablements`, "POST", {request, approval: approved.request, expected: generation});
  element("approval-log").textContent = `已启用 ${enabled.request} · ${describeFrozen(enabled)}`;
  element("notice").textContent = `启用代号 ${enabled.generation} 已发布`;
}));

element("read-enabled").addEventListener("click", () => run(async () => {
  if (!current()) return;
  try {
    const frozen = await api(`detectors/${picker.value}/enablement`);
    element("enabled-note").textContent = `现行启用 · ${describeFrozen(frozen)}`;
    paint({window: frozen.window, points: frozen.points, counts: frozen.counts}, selectPoint);
    element("scope-title").textContent = frozen.device.label;
    element("cut").textContent = `启用 ${frozen.request} · 切面 ${frozen.snapshot_seq} · 修订 ${frozen.revision}`;
    element("notice").textContent = "";
  } catch (error) {
    if (error.code !== "not_enabled") throw error;
    element("enabled-note").textContent = "该探测器还没有启用的窗口";
  }
}));

element("enable-read").addEventListener("click", () => run(async () => {
  if (!current()) return;
  const request = element("enable-request").value.trim();
  const frozen = await api(`detectors/${picker.value}/enablements/${encodeURIComponent(request)}`);
  element("approval-log").textContent = `回执 ${frozen.request} · ${describeFrozen(frozen)}`;
}));
element("demo").addEventListener("click", () => run(async () => {
  const device = "north-cell";
  try { await api("detectors", "POST", {device, label: "北列试片", width: 18, height: 12}); }
  catch (error) { if (error.code !== "device_exists") throw error; }
  const points = [[2,2],[4,3],[5,3],[7,7],[8,7],[9,7],[10,7],[11,7],[14,4],[14,5],[14,6],[13,9],[5,10]];
  const edits = points.map(([x, y]) => ({x, y, plane: "factory", action: "mask", reason: "暗场复核"}));
  edits.push({x: 14, y: 5, plane: "bench", action: "pass", reason: "台架复测放行"},
    {x: 8, y: 4, plane: "bench", action: "mask", reason: "过曝后残影"},
    {x: 9, y: 4, plane: "bench", action: "mask", reason: "过曝后残影"});
  try { await api(`detectors/${device}/edits`, "POST", {request: "example-01", expected: 0, edits}); }
  catch (error) { if (error.code !== "stale_revision") throw error; }
  await refreshDevices(device);
}));
run(() => refreshDevices());
watchVolume(run);
