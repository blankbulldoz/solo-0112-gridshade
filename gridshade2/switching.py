"""确认切换（commit-switch）的崩溃安全流程。

流程严格按下列顺序推进，每步都有崩溃注入点以便复演中断::

    1. 锁内校验当前确实处于 takeover，且没有未确认写入；
    2. 在卷内创建边界代空日志（O_EXCL + fsync + 目录 fsync），
       这一步之后的任何新提交都落入边界代；
    3. 把内存写句柄切到边界代，帧信封切换为 GSW2；
    4. 发布 committed 的 switch.json（临时文件 + 原子 rename + 目录 fsync）。

崩溃在第 4 步发布前：卷上只有 takeover 标记与一个空边界日志，
旧版打开不受影响（空日志是合法代），判定为「仍可回退」。
崩溃在第 4 步发布后：标记已是 committed，下次 v2 开启直接进入已切换态。
"""

from gridshade.disk import atomic_write
from gridshade.encoding import encode

from .errors import SwitchError
from .frames import V2_MAGIC
from .journal import Journal2, create_log, log_path
from .switchmark import (COMMITTED, TAKEOVER, commit_marker, marker_path,
                         publish_marker)

# 注入点：before-boundary / before-publish。仅测试工具使用。
INJECT_POINTS = ("before-boundary", "before-publish")


class InjectedCrash(RuntimeError):
    """测试要求在指定崩溃点中止进程（以退出码 3 模拟 SIGKILL 后的现场）。"""


def commit_switch(engine, *, crash_inject=None):
    if crash_inject is not None and crash_inject not in INJECT_POINTS:
        raise SwitchError("未知崩溃注入点")
    with engine.lock:
        if engine.marker.state != TAKEOVER:
            raise SwitchError("卷不处于接管期，无法确认切换")
        if engine.blocked:
            raise SwitchError("卷存在未确认写入，拒绝切换")
        boundary = engine.journal.generation + 1
        if crash_inject == "before-boundary":
            raise InjectedCrash("注入崩溃：创建边界代日志之前")
        if not log_path(engine.root, boundary).exists():
            create_log(engine.root, boundary)
        replacement = Journal2(engine.root, boundary, V2_MAGIC)
        previous = engine.journal
        engine.journal = replacement
        previous.close()
        committed = commit_marker(engine.marker)
        if crash_inject == "before-publish":
            # 先落一个带独有后缀的临时文件，证明崩溃现场只留下
            # 「takeover 标记 + 边界空日志」，rename 从未发生。
            atomic_write(marker_path(engine.root).with_name("switch-crash.partial"),
                         encode(committed.wire()))
            raise InjectedCrash("注入崩溃：committed 标记原子发布之前")
        publish_marker(engine.root, committed)
        engine.marker = committed
        return {
            "state": COMMITTED,
            "boundary_generation": boundary,
            "frame_magic": V2_MAGIC.decode(),
            "seq": engine.seq,
        }
