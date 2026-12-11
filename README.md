# 栅影 · 探测器遮点卷

栅影供标定人员编辑探测器坏点并确认采集窗口的有效遮罩。打开工作面后可载入示例探测器，点选坐标查看出厂与台架判定，再固定切面与现行值比较。

## 启动

需要 Python 3.11 或更新版本，支持 macOS 和 Linux 的 POSIX 持久卷。Python 后端使用标准库。浏览器直接加载 HTML、CSS 和原生 JavaScript。

```sh
python3 -m gridshade --volume .gridshade-volume --port 8743
```

打开 `http://127.0.0.1:8743`。默认每累积 2,048 行后台刷段。`--auto-rows 0` 切换到手动刷段。工作面可提交刷段或压实，显示占用状态和启动重放结果。卷目录应在存在的父目录下，服务只监听回环地址。

## 采集接口

以下路径均以 `/gridshade/v1/` 开头，请求体使用 `application/json`。

| 操作 | 接口和输入 | 观察结果 |
|---|---|---|
| 登记 | `POST detectors`，字段 `device`、`label`、`width`、`height` | 设备修订 `0`，固定几何 1–512 |
| 设备清单 | `GET detectors?pin=...`，令牌可省略 | 同一切面的设备修订与可见提交序号 |
| 提交 | `POST detectors/{device}/edits`，字段 `request`、`expected`、`edits` | 新提交返回 201 及收据，原样重投返回 200。旧前置修订或请求号复用返回 409 |
| 矩形 | `GET detectors/{device}/window?x=0&y=0&w=10&h=6`，可选 `pin` | 稀疏有效项、各层原因、当前切面及三类计数 |
| 固定 | `POST pins`，空对象 | 固定令牌和当前提交序号 |
| 释放 | `DELETE pins/{token}` | 原切面序号，重复引用返回 404 |
| 收据 | `GET detectors/{device}/receipts/{request}` | 原确认序号、修订、摘要和改动数 |
| 班次切面 | `POST detectors/{device}/shifts`，字段 `shift`、`note` | 登记时钉住当前提交序号，作为该班实际用过的切面 |
| 班次清单 | `GET detectors/{device}/shifts`，可选 `pin` | 各班次绑定的切面序号 |
| 使用记录 | `POST detectors/{device}/usage`，字段 `record`、`shift`、`sampled_at`、窗口与 `coordinates` | 迟到送达返回 201，原样重投 200；坐标缺省取整窗 |
| 记录查询 | `GET detectors/{device}/usage[/{record}]`，可选 `pin` | 记录的采样时间、班次、窗口与坐标及摘要 |
| 迟到追溯 | `POST detectors/{device}/traces`，字段 `order`、`records`(1–64)、可选 `withdraw_order` | 逐坐标决定的可复查工单，原样重投返回原工单 |
| 工单查询 | `GET detectors/{device}/traces[/{order}]`，可选 `pin` | 重新送审、撤回、可继续与待核子单及各自证据 |
| 撤回审计 | `GET detectors/{device}/withdrawals`，可选 `pin` | 跨工单持久保留的每条子单撤回标记 |
| 维护 | `POST maintenance`，`kind` 取 `flush` 或 `compact` | 排队任务编号，已有任务时返回 409 |
| 卷状态 | `GET volume` | 可见序号、检查点、日志代、保留视图、维护进度与启动恢复数据 |

编辑项示例 `{"x":2,"y":1,"plane":"bench","action":"pass","reason":"第二次曝光复测合格"}`。层值可用 `factory` 或 `bench`，操作可用 `mask`、`pass`、`remove`。台架显式放行和移除台架标记具有不同的遮点结果。边界及故障约定见 [项目规格](PROJECT_SPEC.md)。

## 迟到使用记录追溯

探测器样品使用记录可能在暗点复位的恢复批准下发之后才从前一班迟到。追溯把台架层“先临时放行（`pass`）、后遮回（`mask`）”的版本链与各班钉住的切面对回，逐坐标给出可单独复核的子单：

- `resubmit`：采样切面内该坐标确处于台架临时放行，且放行之后存在遮回、当前遮挡仍由该遮回修订保持。子单只引用确实受影响的恢复批准收据，并附采样时间、用过的切面序号、放行区间、遮回序号、原批准修订与摘要、当前有效状态和批准窗口。
- `continue`：采样时该坐标仍按台架遮挡使用，原恢复批准没有被临时放行消费，可继续使用。
- `unverified`：找不到班次、有效标记或原批准引用（如只有出厂遮点、无标记、放行后未遮回、批准已被后续修订取代），留下带机读原因的待核记录。

同一工单只追溯同一批准窗口、至多 64 批使用记录。第二轮可带 `withdraw_order` 撤回前一轮工单的重新送审子单，撤回事实独立承载；其余已有批准不受影响。结论只从稳定切面的版本链和持久收据推导，因此后台刷段、压实并开新切面后，原样重投迟到记录与追溯请求仍能找回原决定和证据。若进程在工单终态确认前中断，重开后该工单显示 `interrupted` 与缺失分片，需用新工单号重提。

## 工作流验证

```sh
python3 -m compileall -q gridshade examples
python3 -m examples.exercise overlay
python3 -m examples.exercise conflict
python3 -m examples.exercise compact
python3 -m examples.exercise torn-tail
python3 -m examples.exercise damaged
python3 -m examples.retrace
```

示例通过真实 HTTP 接口运行，自动分配端口和隔离卷。运行 `python3 -m examples.exercise --help` 查看全部场景。正式自动化测试推迟。
