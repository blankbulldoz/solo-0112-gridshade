from dataclasses import dataclass


@dataclass(frozen=True)
class Row:
    key: str
    seq: int
    value: dict | None

    def wire(self):
        return [self.key, self.seq, self.value]

    @classmethod
    def parse(cls, cell):
        if not isinstance(cell, list) or len(cell) != 3:
            raise ValueError("行结构无效")
        key, seq, value = cell
        if not isinstance(key, str) or not key or type(seq) is not int or seq <= 0:
            raise ValueError("行标识无效")
        if value is not None and not isinstance(value, dict):
            raise ValueError("行值无效")
        return cls(key, seq, value)


def order(row):
    return row.key, row.seq
