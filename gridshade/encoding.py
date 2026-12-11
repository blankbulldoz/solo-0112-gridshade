import hashlib
import json


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def decode(data):
    def reject_constant(value):
        raise ValueError(value)

    return json.loads(data, parse_constant=reject_constant)


def digest(data):
    return hashlib.sha256(data).hexdigest()
