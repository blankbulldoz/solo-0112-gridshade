from dataclasses import dataclass

from .inputs import integer, invalid


@dataclass(frozen=True)
class Window:
    x: int
    y: int
    width: int
    height: int

    @classmethod
    def from_query(cls, query, device):
        def read(name, default):
            try:
                return int(query[name]) if name in query else default
            except (ValueError, TypeError):
                invalid("矩形参数须为整数")

        columns, rows = device["width"], device["height"]
        x = integer(read("x", 0), 0, columns - 1, "横坐标")
        y = integer(read("y", 0), 0, rows - 1, "纵坐标")
        width = integer(read("w", columns - x), 1, columns - x, "窗口宽度")
        height = integer(read("h", rows - y), 1, rows - y, "窗口高度")
        return cls(x, y, width, height)

    def contains(self, x, y):
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height
