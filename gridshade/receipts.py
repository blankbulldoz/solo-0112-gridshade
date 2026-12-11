from .encoding import digest, encode
from .errors import ServiceError
from .inputs import ident
from .keys import ack_key, legacy_receipt_key, receipt_key, receipt_prefix

DEFAULT_SOURCE = "default"


def fingerprint(revision, edits):
    return digest(encode({"expected": revision, "edits": edits}))


def receipt_keys(device, source, request):
    keys = [receipt_key(device, source, request)]
    if source == DEFAULT_SOURCE:
        keys.append(legacy_receipt_key(device, request))
    return keys


def lookup(view, device, source, request):
    """Return the stored receipt for one intake endpoint, if it still exists."""
    for key in receipt_keys(device, source, request):
        value = view.get(key)
        if value is not None:
            return key, value
    return None, None


def acknowledged(view, device, source):
    return view.get(ack_key(device, source))


def number(request):
    """A request number takes part in reconciliation only in canonical decimal form."""
    if not request or not request.isascii() or not request.isdigit() or (len(request) > 1 and request[0] == "0"):
        return None
    value = int(request)
    return value if value <= 2**53 - 1 else None


def entry(device, key):
    """Split a receipt row key into (source, request number), or None if it is not one.

    The legacy layout ``receipt/{device}/{request}`` has no endpoint marker, so it is
    read as the default endpoint and never confused with a source that happens to
    look like a number.
    """
    prefix = receipt_prefix(device)
    if not key.startswith(prefix):
        return None
    parts = key[len(prefix):].split("/")
    if len(parts) == 1:
        source, request = DEFAULT_SOURCE, parts[0]
    elif len(parts) == 2:
        source, request = parts
    else:
        return None
    value = number(request)
    return None if value is None else source, value


def accepted(view, device, source, through):
    """Receipt rows at or below a reconciliation number for one endpoint, by number."""
    rows = {}
    for key, _ in view.matching(receipt_prefix(device)):
        parsed = entry(device, key)
        if parsed is not None and parsed[0] == source and parsed[1] <= through:
            rows[parsed[1]] = key
    return rows


def receipt_rows(view, device, source):
    return {parsed[1]: key for key, _ in view.matching(receipt_prefix(device))
            if (parsed := entry(device, key)) is not None and parsed[0] == source}


def retired(code, message, ack, source):
    return ServiceError(410 if code == "receipt_retired" else 409, code, message, {
        "retired": True, "source": source, "through": ack["through"], "ack_seq": ack["seq"],
    })


def within(value, ack):
    return value is not None and 1 <= value <= ack["through"]


def retry(view, device, source, request, signature):
    key, stored = lookup(view, device, source, request)
    if stored is not None:
        if stored["sha256"] != signature:
            raise ServiceError(409, "request_reused", "请求号已用于另一份提交",
                               {"retired": False, "source": source})
        return {**stored, "replayed": True}
    ack = acknowledged(view, device, source)
    if ack is not None and within(number(request), ack):
        raise retired("request_retired",
                      "该请求号属于已对账范围，即使内容不同也不会再生效", ack, source)
    return None


def find_receipt(engine, device, source, request):
    source = DEFAULT_SOURCE if source is None else ident(source, "录入端")
    with engine.view() as view:
        _, value = lookup(view, device, source, request)
        if value is not None:
            return value
        ack = acknowledged(view, device, source)
        if ack is not None and within(number(request), ack):
            raise retired("receipt_retired", "该收据已按对账范围回收，不再保留完整副本", ack, source)
        raise ServiceError(404, "receipt_missing", "未找到确认收据", {"retired": False, "source": source})
