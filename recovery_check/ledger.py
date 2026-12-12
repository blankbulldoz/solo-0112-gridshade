"""客户侧独立收据账本。

账本保存在卷之外的 JSONL 文件，只记录客户端实际收到 201/200 确认的事务，
恢复后逐笔与服务端 GET receipts 核对——它是“客户已收到的确认”的独立证据，
不读取卷内任何文件。
"""
import json
from pathlib import Path


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.records = []
        self._stream = self.path.open("a", encoding="utf-8")

    def record(self, *, request, revision, seq, changes, sha256, replayed, body, phase):
        entry = {"request": request, "revision": revision, "seq": seq, "changes": changes,
                 "sha256": sha256, "replayed": replayed, "body": body, "phase": phase}
        self.records.append(entry)
        self._stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        self._stream.flush()

    def close(self):
        self._stream.close()

    def seqs(self):
        return sorted(entry["seq"] for entry in self.records)

    def by_request(self):
        return {entry["request"]: entry for entry in self.records}

    @classmethod
    def load(cls, path):
        ledger = object.__new__(cls)
        ledger.path = Path(path)
        ledger.records = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]
        ledger._stream = None
        return ledger
