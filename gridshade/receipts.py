from .encoding import digest, encode
from .errors import ServiceError
from .keys import receipt_key


def fingerprint(revision, edits):
    return digest(encode({"expected": revision, "edits": edits}))


def retry(view, key, signature):
    stored = view.get(key)
    if stored is None:
        return None
    if stored["sha256"] != signature:
        raise ServiceError(409, "request_reused", "请求号已用于另一份提交")
    return {**stored, "replayed": True}


def find_receipt(engine, device, request):
    with engine.view() as view:
        value = view.get(receipt_key(device, request))
        if value is None:
            raise ServiceError(404, "receipt_missing", "未找到确认收据")
        return value
