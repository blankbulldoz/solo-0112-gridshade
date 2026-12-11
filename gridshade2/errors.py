"""v2 持久格式专用错误类型。

与 v1 的 :class:`gridshade.errors.VolumeError` 同构，便于 CLI 以同样的
退出码 2 报告「卷没有开启」。
"""


class VolumeError(Exception):
    """卷无法安全开启（格式代次不符、校验失败或状态不允许）。"""


class SwitchError(Exception):
    """确认切换流程本身不满足前置条件。"""
