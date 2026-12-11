from .inputs import integer, invalid, text


def normalize(edits, device):
    if not isinstance(edits, list) or not 1 <= len(edits) <= 128:
        invalid("每次提交须含 1 至 128 个坐标改动")
    points = {}
    for edit in edits:
        if not isinstance(edit, dict):
            invalid("坐标改动格式无效")
        x = integer(edit.get("x"), 0, device["width"] - 1, "横坐标")
        y = integer(edit.get("y"), 0, device["height"] - 1, "纵坐标")
        plane, action = edit.get("plane"), edit.get("action")
        if plane not in ("factory", "bench") or action not in ("mask", "pass", "remove"):
            invalid("遮点层或操作无效")
        if plane == "factory" and action == "pass":
            invalid("只有台架层可以显式放行")
        key = (y, x, plane)
        if key in points:
            invalid("同一层和坐标在一次提交中只能出现一次")
        reason = None if action == "remove" else text(edit.get("reason"), "原因", 72)
        points[key] = {"x": x, "y": y, "plane": plane, "action": action, "reason": reason}
    return [points[key] for key in sorted(points)]
