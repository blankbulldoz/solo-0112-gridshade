def device_key(device):
    return f"device/{device}"


def point_prefix(device):
    return f"point/{device}/"


def point_key(device, x, y, plane):
    return f"{point_prefix(device)}{y:04d}/{x:04d}/{plane}"


def receipt_key(device, request):
    return f"receipt/{device}/{request}"


def approval_prefix(device):
    return f"approval/{device}/"


def approval_scope():
    return "approval/"


def approval_key(device, request):
    return f"{approval_prefix(device)}{request}"


def enablement_key(device, request):
    return f"enablement/{device}/{request}"


def enabled_key(device):
    return f"enabled/{device}"
