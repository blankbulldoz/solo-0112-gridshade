def device_key(device):
    return f"device/{device}"


def point_prefix(device):
    return f"point/{device}/"


def point_key(device, x, y, plane):
    return f"{point_prefix(device)}{y:04d}/{x:04d}/{plane}"


def receipt_prefix(device):
    return f"receipt/{device}/"


def legacy_receipt_key(device, request):
    return f"{receipt_prefix(device)}{request}"


def receipt_key(device, source, request):
    return f"{receipt_prefix(device)}{source}/{request}"


def ack_prefix(device):
    return f"ack/{device}/"


def ack_key(device, source):
    return f"{ack_prefix(device)}{source}"
