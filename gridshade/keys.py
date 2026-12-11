def device_key(device):
    return f"device/{device}"


def point_prefix(device):
    return f"point/{device}/"


def point_key(device, x, y, plane):
    return f"{point_prefix(device)}{y:04d}/{x:04d}/{plane}"


def receipt_key(device, request):
    return f"receipt/{device}/{request}"


def studio_prefix(device):
    return f"studio/{device}/"


def studio_key(device, region_id):
    return f"{studio_prefix(device)}{region_id}"


def studio_swap_key(device, request):
    return f"studioswap/{device}/{request}"
