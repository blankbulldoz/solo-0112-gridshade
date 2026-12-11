def device_key(device):
    return f"device/{device}"


def point_prefix(device):
    return f"point/{device}/"


def point_key(device, x, y, plane):
    return f"{point_prefix(device)}{y:04d}/{x:04d}/{plane}"


def stamp_key(device, x, y, plane):
    """Last accepted write revision for one layer and coordinate."""
    return f"stamp/{device}/{y:04d}/{x:04d}/{plane}"


def receipt_key(device, request):
    return f"receipt/{device}/{request}"
