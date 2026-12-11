import re

from .errors import ServiceError

IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")


def invalid(message):
    raise ServiceError(400, "invalid_input", message)


def ident(value, label):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        invalid(f"{label}须为 1 至 48 位小写字母、数字、横线或下划线")
    return value


def integer(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        invalid(f"{label}须为 {minimum} 至 {maximum} 的整数")
    return value


def text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        invalid(f"{label}须为 1 至 {limit} 个字符")
    value = value.strip()
    try:
        value.encode()
    except UnicodeError:
        invalid(f"{label}含无效字符")
    return value
