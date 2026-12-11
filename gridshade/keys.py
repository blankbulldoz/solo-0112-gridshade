def device_key(device):
    return f"device/{device}"


def point_prefix(device):
    return f"point/{device}/"


def point_key(device, x, y, plane):
    return f"{point_prefix(device)}{y:04d}/{x:04d}/{plane}"


def receipt_key(device, request):
    return f"receipt/{device}/{request}"


def shift_key(device, shift):
    return f"shift/{device}/{shift}"


def shift_prefix(device):
    return f"shift/{device}/"


def usage_key(device, record):
    return f"usage/{device}/{record}"


def usage_prefix(device):
    return f"usage/{device}/"


def trace_key(device, order):
    return f"trace/{device}/{order}"


def trace_prefix(device):
    return f"trace/{device}/"


def trace_chunk_key(device, order, chunk):
    return f"{trace_key(device, order)}/chunk/{chunk:04d}"


def withdraw_key(device, order, x, y):
    return f"withdraw/{device}/{order}/{y:04d}/{x:04d}"


def withdraw_prefix(device):
    return f"withdraw/{device}/"
