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
| 矩形 | `GET detectors/{device}/window?x=0&y=0&w=10&h=6`，可选 `pin` | 稀疏有效项、各层原因、当前切面、三类计数及窗内台架 `bench_digest` |
| 整窗换面 | `POST detectors/{device}/swap`，字段 `request`、`base`、`x`、`y`、`w`、`h`、`marks` | 一次事务换掉矩形内的台架面：清除新记录未列出的旧台架标记、写入新记录。新提交返回 201 及收据，原样重投返回 200，窗内台架状态已变动返回 409 `window_changed` |
| 固定 | `POST pins`，空对象 | 固定令牌和当前提交序号 |
| 释放 | `DELETE pins/{token}` | 原切面序号，重复引用返回 404 |
| 收据 | `GET detectors/{device}/receipts/{request}` | 原确认序号、修订、摘要和改动数 |
| 维护 | `POST maintenance`，`kind` 取 `flush` 或 `compact` | 排队任务编号，已有任务时返回 409 |
| 卷状态 | `GET volume` | 可见序号、检查点、日志代、保留视图、维护进度与启动恢复数据 |

编辑项示例 `{"x":2,"y":1,"plane":"bench","action":"pass","reason":"第二次曝光复测合格"}`。层值可用 `factory` 或 `bench`，操作可用 `mask`、`pass`、`remove`。台架显式放行和移除台架标记具有不同的遮点结果。边界及故障约定见 [项目规格](PROJECT_SPEC.md)。

### 整窗换面

台架复测结束时按矩形范围换掉整面台架记录，而不是拆成多笔 128 点提交。先读取同一矩形取得 `bench_digest`（只含窗内台架状态，不受出厂层与窗外标记影响），再提交：

```json
{"request":"retest-7","base":"读取返回的 bench_digest","x":0,"y":0,"w":64,"h":64,
 "marks":[{"x":12,"y":20,"action":"mask","reason":"复测保留"},
          {"x":13,"y":20,"action":"pass","reason":"复测放行"}]}
```

提交在一次持久帧内完成：清除窗内新记录未列出的旧台架标记、写入 `marks`，并递增设备修订。出厂层从不改动，仍参与窗内叠合；撤销台架放行后会重新露出出厂遮点。矩形外的台架标记不受影响。`marks` 允许为空（清空该窗的台架面），最多 4096 项，每项须落在矩形内。

读取方只会看到完整的旧窗或完整的新窗：换面前后的窗口位于相邻提交序号，不会混合。若读取后有人在窗内改动台架标记（普通编辑或另一次换面），提交整次拒绝并返回当前 `base`，不产生收据；出厂层编辑与窗外台架编辑不属于该基准，互不冲突。整窗替换作为单笔事务写入日志，进程被急停后重开卷应得到同一窗口和同一收据。

## 工作流验证

```sh
python3 -m compileall -q gridshade examples
python3 -m examples.exercise overlay
python3 -m examples.exercise conflict
python3 -m examples.exercise swap
python3 -m examples.exercise swap-empty
python3 -m examples.exercise swap-window
python3 -m examples.exercise swap-writer
python3 -m examples.exercise swap-reopen
python3 -m examples.exercise compact
python3 -m examples.exercise torn-tail
python3 -m examples.exercise damaged
```

示例通过真实 HTTP 接口运行，自动分配端口和隔离卷。运行 `python3 -m examples.exercise --help` 查看全部场景。正式自动化测试推迟。
