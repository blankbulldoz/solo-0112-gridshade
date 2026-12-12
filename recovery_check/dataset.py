"""固定输入构造：同一套坐标序列用于所有崩溃与拒绝场景。

几何 64×64 = 4096 个坐标，全部至少被一次编辑触及（实际改动 4224 项），
并覆盖规格要求的三类语义：
- 出厂遮点（factory mask）与出厂移除；
- 台架放行（bench pass，压住出厂遮点）；
- 台架遮点后撤除（bench remove），回落到出厂层有效值。

每次提交 128 个不同层/坐标，符合 1–128 的整批前置校验。
"""
from dataclasses import dataclass, field

DEVICE = "ridge-chip"
WIDTH = 64
HEIGHT = 64


def edit(x, y, plane, action, reason):
    return {"x": x, "y": y, "plane": plane, "action": action, "reason": reason}


def _grid(skip=()):
    for y in range(HEIGHT):
        for x in range(WIDTH):
            if (x, y) in skip:
                continue
            yield x, y


@dataclass
class PlannedCommit:
    request: str
    expected: int
    edits: list
    note: str = ""


@dataclass
class Dataset:
    device: str = DEVICE
    width: int = WIDTH
    height: int = HEIGHT
    commits: list = field(default_factory=list)
    coordinates_touched: int = 0

    def all_requests(self):
        return [commit.request for commit in self.commits]


def build_dataset():
    commits = []
    revision = 0
    touched = set()
    seq = 0

    def push(request, edits, note):
        nonlocal revision, seq
        commits.append(PlannedCommit(request, revision, edits, note))
        revision += 1
        seq += 1
        for item in edits:
            touched.add((item["x"], item["y"]))

    batch = []

    # 阶段 A：出厂遮点，覆盖全部 4096 个坐标（32 批 × 128）。
    for index, (x, y) in enumerate(_grid()):
        batch.append(edit(x, y, "factory", "mask", f"出厂坏点登记 {x}-{y}"))
        if len(batch) == 128:
            push(f"factory-{len(commits):03d}", batch, "出厂遮点")
            batch = []
    assert not batch

    # 阶段 B：台架显式放行 64 个出厂遮点（左上 8×8）。
    bench_pass = [
        edit(x, y, "bench", "pass", "台架复测合格，显式放行")
        for y in range(8) for x in range(8)
    ]
    for offset in range(0, len(bench_pass), 128):
        push(f"bench-pass-{len(commits):03d}", bench_pass[offset:offset + 128], "台架放行")

    # 阶段 C：台架遮点 32 个（右上区域），随后整批撤除以验证回落。
    bench_mask = [
        edit(x, y, "bench", "mask", "台架复核新增遮点")
        for y in range(8) for x in range(WIDTH - 8, WIDTH)
    ]
    push(f"bench-mask-{len(commits):03d}", bench_mask, "台架遮点")
    bench_remove = [
        edit(x, y, "bench", "remove", None)
        for y in range(8) for x in range(WIDTH - 8, WIDTH)
    ]
    push(f"bench-remove-{len(commits):03d}", bench_remove, "撤销后台架标记回落出厂层")

    # 阶段 D：出厂移除 8 个（底部一行），多点编辑再次验证原子可见性。
    factory_remove = [edit(x, HEIGHT - 1, "factory", "remove", None) for x in range(8)]
    push(f"factory-remove-{len(commits):03d}", factory_remove, "出厂移除")

    return Dataset(commits=commits, coordinates_touched=len(touched))


# 崩溃窗口里并发提交的坐标：选出厂移除造成的真正无标记点（末行 x=4..7），
# 这样每一笔并发遮点都会让稀疏计数可观测地 +1，最多 4 笔。
def concurrent_point(serial):
    return 4 + serial, HEIGHT - 1
