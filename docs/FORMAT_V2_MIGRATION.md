# 栅影持久格式 v2 迁移说明

本文档说明第二版持久格式的磁盘布局、接管与回退语义、确认切换的崩溃
安全流程，以及可复跑兼容验证的覆盖范围。两代程序共用同一套标定、叠合、
复核与 HTTP 契约，差异只在持久层。

## 1. 两代格式对照

| 维度 | v1（旧版 `gridshade`） | v2（新版 `gridshade2`） |
|---|---|---|
| 日志帧魔数 | `GSW1` | `GSW2`（接管期仍写 `GSW1`） |
| 帧头 | `>4sII`：魔数、负载长度、CRC32 | `>4sIBB32s`：魔数、长度、标志位、保留字节、BLAKE2b-256 摘要 |
| 负载 | `Row` 线格式 JSON | 完全相同的 `Row` 线格式 JSON |
| 清单 `catalog.json` | `format: 1` | 接管期保持 1；切换并刷段后发布 `format: 2`，附 `frame_generations` |
| 不可变段 `run-*.seg` | 排序行 + sha256 摘要 | 线格式与校验规则不变，两代共用段读写代码 |
| 格式标记 | 无 | `switch.json`：`takeover` / `committed` |
| 写租约 | `owner.lock` 独占 flock | 同一把锁，同一时刻仍只允许一个写进程 |

帧负载、段文件、键命名与收据语义在两代之间逐字节兼容，因此同一份数据
可以被两代程序按各自允许的状态读取。

## 2. 卷状态机

```
                 v2 serve --takeover
   纯 v1 卷 ───────────────────────────► takeover（接管期）
      ▲                                     │
      │ v1 可随时回退开启                    │ commit-switch
      │ （标记缺失或 takeover 都放行）       ▼
      └──────────────────────────────► committed（已确认切换）
                                            │
                                     仅 v2 可开启；v1 拒绝且零写入
```

`switch.json` 内容示例：

```json
{"format":2,"state":"takeover","base_seq":177,"commit_generation":5,
 "published_by":"gridshade2"}
```

* `base_seq`：接管发布时的可见提交序号，用于事后核对接管基线；
* `commit_generation`：确认切换的边界日志代。该代之前只允许 `GSW1`，
  该代及之后只允许 `GSW2`；
* 标记一律以「临时文件 + `os.replace` + 目录 fsync」原子发布，崩溃只可能
  留下「无标记 / 完整旧标记 / 完整新标记」三种可判定结果，`.partial`
  文件不参与状态判定。

### 各状态下的开启规则

| 卷状态 | v1 开启 | v2 开启 |
|---|---|---|
| 无标记（纯 v1） | 正常 | 须显式 `--takeover`，先完整校验再发布 takeover 标记 |
| `takeover` | 正常（回退） | 正常，仅允许追加 `GSW1` 帧，清单必须保持 `format: 1` |
| `committed` | 拒绝，退出码 2，稳定标识 `REFUSED_VOLUME_SWITCHED`，全程零写入 | 正常，按边界代强制帧魔数，允许 `format: 1/2` 清单 |
| 标记损坏 | 不适用 | 拒绝开启（卷代次不明确，不允许猜测） |

## 3. 接管期为什么仍可回退

v2 在 `takeover` 状态下把新事务封装成 **`GSW1` 帧**追加进当前日志代，
清单也继续发布 `format: 1`。因此接管期产生的每一笔确认，旧版程序回退
开启时都能用原生 v1 重放路径读回，收据序号、修订与摘要完全一致。只有
值班员执行 `commit-switch` 之后，v2 才会创建边界代并切换到 `GSW2` 信封。

## 4. 确认切换的崩溃安全流程

`commit-switch` 严格按顺序执行，每一步都可崩溃注入复演：

1. 锁内校验卷处于 `takeover` 且无未确认写入；
2. `O_EXCL` 创建边界代空日志并 fsync 目录（注入点 `before-boundary`）；
3. 写句柄切到边界代，帧信封切换为 `GSW2`；
4. 原子发布 `committed` 标记（注入点 `before-publish`，只留下
   `switch-crash.partial`，rename 不发生）。

中断后的判定：

* 第 4 步发布前崩溃：卷上只有 `takeover` 标记与一个空边界日志。空日志是
  合法代，v1 开启不受影响，`switch-status` 判定 `rollback_possible: true`；
* 第 4 步发布后崩溃：标记已是 `committed`，下次 v2 开启直接进入已切换态，
  v1 必须拒绝。

## 5. 短帧与损坏处理

两代沿用同一规则：仅最后一代日志末端的短帧可裁；完整帧校验失败、前代
短帧、日志代缺失或不连续、事务序号失序都拒绝开启。v2 的帧解析器按卷状态
施加速代次约束——接管期出现 `GSW2`、或已切换卷的旧代出现 `GSW2` 都会被
拒绝，防止跨状态写入污染可回退窗口。

## 6. 两层窗口与收据核对

验证脚本在每个关键切面同时核对：

* **现行窗口**：`GET .../window` 的出厂/台架两层叠合结果、三类计数；
* **固定窗口**：`POST pins` 得到的稳定切面，同切面下与现行读逐点一致；
* **收据**：全部提交的 `seq / revision / changes / sha256`，含原请求重投
  返回的原收据（200, `replayed: true`）与请求号挪用的 409 冲突。

## 7. 验证怎么跑

```sh
python3 -m compileall -q gridshade gridshade2 migration_tests
python3 migration_tests/run_all.py
```

剧本在系统临时目录从零构建卷，真实子进程驱动两代 HTTP 服务，覆盖：

1. v1 写 **160 批 × 128 改动**，第 50/100/150 批后手动刷段，形成 **3 个旧段**，
   再留 **16 笔已确认未入段**编辑，随后 SIGKILL 急停；
2. v2 `--takeover` 接手，校验重放结果与急停前一致；
3. 台架放行压住出厂遮点、撤销恢复下层；原请求重投返回原收据、挪用冲突 409；
4. 复制卷并只在最后一代日志末端制造不完整帧，v2 接手裁掉 14 字节后数据一致；
5. 接管期再写 **16 笔**，中途硬重开 **两次**，全程 `GSW1`；
6. 交回 v1 回退开启，逐笔核对接管期全部确认与两层窗口；
7. 两档崩溃注入复演确认切换中断，每次都能判定卷仍可由旧版接手；
8. 干净确认切换：v2 在边界代写 `GSW2`，v1 拒绝开启且卷字节指纹不变；
9. 全部原收据与两层窗口终检；两代从启动到可接收第一笔编辑均 **≤ 2 秒**
   （实测约 50–90 毫秒）。

## 8. CLI 速览

```sh
# v1（入口与参数不变）
python3 -m gridshade --volume DIR --port 8743

# v2 首次接管 / 日常开启
python3 -m gridshade2 serve --volume DIR --takeover --port 8744
python3 -m gridshade2 serve --volume DIR --port 8744

# 只读判定卷归属
python3 -m gridshade2 switch-status --volume DIR

# 确认切换（--crash-inject 仅用于复演中断）
python3 -m gridshade2 commit-switch --volume DIR
python3 -m gridshade2 commit-switch --volume DIR --crash-inject before-publish
```
