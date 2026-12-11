from dataclasses import dataclass

from .inputs import integer, invalid


@dataclass(frozen=True)
class Window:
    x: int
    y: int
    width: int
    height: int

    @classmethod
    def from_mapping(cls, values, device):
        def read(name, default):
            try:
                return int(values[name]) if name in values else default
            except (ValueError, TypeError):
                invalid("矩形参数须为整数")

        columns, rows = device["width"], device["height"]
        x = integer(read("x", 0), 0, columns - 1, "横坐标")
        y = integer(read("y", 0), 0, rows - 1, "纵坐标")
        width = integer(read("w", columns - x), 1, columns - x, "窗口宽度")
        height = integer(read("h", rows - y), 1, rows - y, "窗口高度")
        return cls(x, y, width, height)

    @classmethod
    def from_query(cls, query, device):
        return cls.from_mapping(query, device)

    @classmethod
    def from_record(cls, record):
        return cls(record["x"], record["y"], record["width"], record["height"])

    def wire(self):
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    def contains(self, x, y):
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height
