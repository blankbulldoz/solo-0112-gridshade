from .devices import require_device
from .errors import ServiceError
from .inputs import ident, integer
from .keys import ack_key
from .receipts import DEFAULT_SOURCE, accepted, receipt_rows


def confirm(engine, device, body):
    source = ident(body.get("source", DEFAULT_SOURCE), "录入端")
    through = integer(body.get("through"), 1, 2**53 - 1, "确认编号")

    def prepare(view, seq):
        require_device(view, device)
        ack = view.get(ack_key(device, source))
        floor = ack["through"] if ack is not None else 0
        if through <= floor:
            return {}, {**ack, "replayed": True}
        rows = accepted(view, device, source, through)
        missing = [value for value in range(floor + 1, through + 1) if value not in rows]
        if missing:
            raise ServiceError(409, "ack_gap", "确认范围缺少已接受的请求号", {
                "source": source, "through": floor, "missing": missing[:32], "missing_total": len(missing),
                "retired": False,
            })
        record = {"device": device, "source": source, "through": through, "previous": floor,
                  "reclaimed": len(rows), "seq": seq}
        changes = {ack_key(device, source): record}
        for key in rows.values():
            changes[key] = None
        return changes, {**record, "replayed": False}

    return engine.write(prepare)


def summarize(engine, device, source=None):
    source = DEFAULT_SOURCE if source is None else ident(source, "录入端")
    with engine.view() as view:
        require_device(view, device)
        ack = view.get(ack_key(device, source))
        rows = receipt_rows(view, device, source)
        return {"device": device, "source": source, "through": ack["through"] if ack else 0,
                "ack": ack, "retained": sorted(rows), "retained_total": len(rows)}
