# 卷恢复验证（值班可重复执行）

验证“后台整理中途掉进程，卷重开后能否逐笔对上客户已收到的确认”。全部流量经
服务原有 HTTP 入口（`python3 -m gridshade`），每个场景使用独立临时卷，客户收据
保存在卷之外的独立账本，不读取服务内存。

## 运行

```sh
python3 -m compileall -q gridshade examples recovery_check
python3 -m recovery_check                     # 六场景全量，约 4 秒
python3 -m recovery_check --repeat 3          # 重复执行，校验判定一致性
python3 -m recovery_check --only torn-tail    # 单场景
python3 -m recovery_check --workdir ./out --keep   # 保留卷与证据
```

退出码：`0` 全部判定符合预期；`1` 允许恢复/必须拒绝的判定不符；`3` 重复轮次间
判定不一致。整套（含 `--repeat 3`）在 30 秒内完成。

## 固定输入

64×64 = **4,096 个坐标全部至少被一次编辑触及**，36 笔提交，每批 128 个不同层/
坐标（见 `dataset.py`），覆盖三类必需语义：

| 语义 | 输入 | 终态断言 |
|---|---|---|
| 出厂遮点 | 全部 4,096 坐标 `factory mask` | 多点编辑整笔可见 |
| 台架放行 | 左上 8×8 `bench pass` | 显式放行压住出厂遮点，两层记录都在 |
| 撤销回落 | 右上 8×8 先 `bench mask` 再整批 `bench remove` | 台架层无记录，回落出厂遮点 |
| 出厂移除 | 末行 8 个 `factory remove` | 不占稀疏列表 |

## 六个场景与判定

### 允许恢复（3 个）

1. **flush-pre-publish · 刷段发布前急停**
   故障注入在不可变段已 fsync、下一代日志已建、旧内存层已冻结，但
   `catalog.json` 原子替换**之前** SIGKILL。
   急停可见：清单检查点仍为 0、存在未被清单引用的 `run-*.seg`、两代日志、
   `crash-flush-before-manifest.json` 标记。重开后 38 笔全部由日志重放
   （`replayed=38, trimmed_bytes=0`），孤立段按既有恢复规则回收。
2. **compact-published · 压实发布后急停**
   故障注入在清单 `os.replace` + 目录 fsync **之后** SIGKILL。
   急停可见：清单已切换到压实段引用、检查点 37、仅下一代日志含 1 帧。
   重开后只重放检查点之后的 1 笔。
   两个场景的 `publication_boundary` 字段让值班员直接区分发布前/发布后。
3. **torn-tail · 末帧写了一半**
   在最新代日志末端手工追加半帧（帧头完整、载荷截断）。整笔事务不得出现：
   收据 404、不参与重放；首次开启仅裁这一次（`trimmed_bytes` 等于半帧长度），
   再次开启 `trimmed_bytes=0`，两次重放得到同一可见结果。

### 必须拒绝且不得自动抹去证据（3 个）

4. **swapped-frames**：调换最新代日志里两笔完整帧的位置 → 序号失序，退出码 2、
   报“事务序号不连续”。
5. **corrupt-frame**：翻转一笔完整帧载荷字节 → CRC 不符，报“日志帧校验失败”。
6. **corrupt-segment**：翻转已发布不可变段字节 → 摘要不符，报“不可变段无效”。

三个拒绝场景都比对拒绝开启前后的全卷文件哈希，确认服务没有删除或改写任何
证据文件。

## 并发与收据对账

- 维护任务运行期间用 4 个线程并发提交到不同坐标：恰 1 笔成功、其余 409
  `stale_revision`；急停可能发生在赢家 fsync 之后、回复到达之前，该笔不进客户
  账本，恢复后凭请求号原体重投，按 200 幂等重放 / 409 后查收据 / 201 新提交三
  种实际结果归类（`post_reopen` 字段），冲突方恢复后串行重提。
- 卷外 JSONL 账本（`client-receipts-*.jsonl`）只登记客户实际收到的 201/200，
  每个允许恢复的场景都**重开两次并逐笔对账**：调用
  `GET .../receipts/{request}` 核对 seq、revision、changes、sha256 完全一致，
  两次恢复的可见序号相同。
- 多点编辑原子性由两条独立路径证明：本地按账本重放的期望终态与现行窗口逐层
  比对；直接解析 WAL 帧/段，确认每个已确认序号下的点数等于该笔编辑数
  （整帧可见或整帧缺失）。压实场景使用压实前采集的帧证据，因为压实合并本就
  会回收旧版本行。
- 进程内固定切面在 torn-tail 场景验证：固定后经历刷段与新写入，固定读的序号
  和内容保持不变；跨进程后固定令牌按规格失效（404 `pin_missing`）。

## 证据产物（`--workdir` 目录）

```
run-N/
  report.json                 # 每场景完整报告（含急停前后卷快照）
  client-receipts-*.jsonl     # 卷外客户收据账本
  volume-*/                   # --keep 时保留的隔离卷
    catalog.json              # 发布检查点（high/cutoff/runs）
    journal-*.wal             # 逐代日志与帧（complete/short/checksum-bad）
    run-*.seg                 # 不可变段
    crash-*.json              # 急停实际到达阶段的现场标记
summary.json                  # 耗时、一致性与各场景判定
```

## 实现边界

- 故障注入器 `crash_launcher.py` 只做装配：复用原 `Engine/Maintenance/Server`
  与原始布局函数，仅在发布边界替换为带 SIGKILL 的同构函数，不复制业务逻辑；
  未设 `GRIDSHADE_FAULT` 时与原入口行为一致。
- 子进程 `PYTHONPATH` 被重写为受信任的工作区根并禁用用户 site，卷目录不在
  模块搜索路径上，卷内植入的 `json.py` 等不会被导入。
- 崩溃模型限定为宿主 POSIX 文件系统遵守同步语义时的进程崩溃（SIGKILL），
  与项目规格一致。
