"""可重复执行的卷恢复验证（隔离卷、真实 HTTP 入口）。

场景：
- flush-pre-publish  刷段清单项写入前急停（发布前）
- compact-published  压实清单发布后急停（发布后）
- torn-tail          末帧写了一半
- swapped-frames     调换两笔完整记录
- corrupt-frame      破坏一笔完整记录的校验
- corrupt-segment    破坏已发布不可变段
"""
