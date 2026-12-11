# 栅影 · 探测器遮点卷

栅影供标定人员编辑探测器坏点并确认采集窗口的有效遮罩。打开工作面后可载入示例探测器，点选坐标查看出厂与台架判定，再固定切面与现行值比较。

## 启动

需要 Python 3.11 或更新版本，支持 macOS 和 Linux 的 POSIX 持久卷。Python 后端使用标准库。浏览器直接加载 HTML、CSS 和原生 JavaScript。

```sh
python3 -m gridshade --volume .gridshade-volume --port 8743
```

打开 `http://127.0.0.1:8743`。默认每累积 2,048 行后台刷段。`--auto-rows 0` 切换到手动刷段。工作面可提交刷段或压实，显示占用状态和启动重放结果。卷目录应在存在的父目录下，服务只监听回环地址。

## 进程交接

同一台主机上换班时，接任者用同一卷目录和同一监听地址启动，并给出等待时长：

```sh
python3 -m gridshade.handover .gridshade-volume --probe      # 只读探测一次
python3 -m gridshade.handover .gridshade-volume --await 30   # 等旧写者退出，最长 30 秒
python3 -m gridshade --volume .gridshade-volume --port 8743 --handover-wait 30
```

`--handover-wait` 期间接任者反复争用卷占用，旧进程一退出就接手并完成裁短尾；等到上限仍未拿到，就以退出码 75 结束，表示「仍被接手」。卷本身拒绝打开（坏帧、段摘要不符、断代等）时退出码为 2，且不会创建或改写任何卷文件。正常启动打印就绪行并给写者标识，每个响应都带 `X-Gridshade-Writer`，`GET handover` 返回当前写者、可见序号、检查点与是否接受写入。

`handover --probe` 与 `--await` 都是只读入口：它们只扫描日志与段，不裁短尾、不发布清单、不改写占用文件，因此不会把被拒卷标成可写。探测输出中的 `state` 取值：

| state | 含义 | 退出码 | `can_write` |
|---|---|---|---|
| `new` | 空目录，启动时新建 | 0 | 否，若已有人持有 |
| `ready` | 卷完整，无人持有 | 0 | `true` |
| `recovering` | 卷完整，上一写者无正常停止记录（崩溃） | 0 | `true` |
| `held` | 卷完整，但仍有进程持有 | 75 | `false` |
| `contended` | 等待超时，旧写者仍未退出 | 75 | `false` |
| `refused` | 卷拒绝打开，`detail` 给出原因 | 2 | `false` |

交接前后采集端继续使用同一地址和同一请求号：已确认的提交重投返回原收据（200），不会二次生效。等待入口是给值班脚本用的：`--await` 在旧写者退出后退出 0，超时仍占用退出 75，卷被拒退出 2，三种情况都不会让接任者提前就绪。`examples/handover.py` 用三份隔离演练卷逐项验证换班、活动日志短尾与坏帧。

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
| 交接 | `GET handover` | 当前写者、序号、检查点、是否接受写入 |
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
python3 -m examples.handover            # 三种交接工况一起演练
python3 -m examples.handover torn-tail
```

示例通过真实 HTTP 接口运行，自动分配端口和隔离卷。`examples/handover.py` 每份演练卷都包含三个已发布段、16 笔已确认但未刷段的编辑，以及一个每 50 毫秒提交一笔的客户端；它用退出码 0 表示三种工况全部通过，具体数据从标准输出读取。运行 `python3 -m examples.exercise --help` 查看全部场景。正式自动化测试推迟。
