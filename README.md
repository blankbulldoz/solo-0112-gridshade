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
| 维护 | `POST maintenance`，`kind` 取 `flush` 或 `compact` | 排队任务编号，已有任务时返回 409 |
| 卷状态 | `GET volume` | 可见序号、检查点、日志代、保留视图、维护进度与启动恢复数据 |

编辑项示例 `{"x":2,"y":1,"plane":"bench","action":"pass","reason":"第二次曝光复测合格"}`。层值可用 `factory` 或 `bench`，操作可用 `mask`、`pass`、`remove`。台架显式放行和移除台架标记具有不同的遮点结果。边界及故障约定见 [项目规格](PROJECT_SPEC.md)。

## 工作流验证

```sh
python3 -m compileall -q gridshade examples
python3 -m examples.exercise overlay
python3 -m examples.exercise conflict
python3 -m examples.exercise compact
python3 -m examples.exercise torn-tail
python3 -m examples.exercise damaged
```

示例通过真实 HTTP 接口运行，自动分配端口和隔离卷。运行 `python3 -m examples.exercise --help` 查看全部场景。正式自动化测试推迟。

## 第二版持久格式与迁移

`gridshade2` 是第二版持久格式程序，业务契约与 v1 完全一致，差异只在持久层：新日志帧 `GSW2` 使用 BLAKE2b-256 摘要与标志位，卷根目录的 `switch.json` 记录 `takeover` / `committed` 状态。接管期仍写 v1 的 `GSW1` 帧，旧版服务可随时回退开启；值班员确认切换后才启用 `GSW2`，此后旧版程序开启该卷会被明确拒绝（退出码 2，`REFUSED_VOLUME_SWITCHED`）且不改写任何字节。格式细节与崩溃安全流程见 [格式迁移说明](docs/FORMAT_V2_MIGRATION.md)。

```sh
# 首次接管纯 v1 卷（之后开启无需再加 --takeover）
python3 -m gridshade2 serve --volume .gridshade-volume --takeover --port 8744
# 只读判定卷当前归属：legacy / takeover / committed
python3 -m gridshade2 switch-status --volume .gridshade-volume
# 确认切换；--crash-inject 可复演 rename 前后的中断现场
python3 -m gridshade2 commit-switch --volume .gridshade-volume
```

可复跑的兼容验证（单元测试 + 真实子进程端到端剧本，临时目录从零建卷）：

```sh
python3 -m compileall -q gridshade gridshade2 migration_tests
python3 migration_tests/run_all.py
```

剧本覆盖 160 批 × 128 改动形成 3 个旧段、16 笔未入段确认与急停、v2 接管（台架放行/撤销、原请求重投、仅末帧不完整的卷副本）、接管期 16 笔编辑与两次重开、v1 回退逐笔核对、确认切换中断判定、切换后旧版零改写拒绝，以及两代启动到首笔编辑 ≤ 2 秒的预算核对。
