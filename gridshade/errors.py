class ServiceError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class VolumeError(Exception):
    """A durable volume could not be opened safely."""


class VolumeContended(VolumeError):
    """Another live process holds the volume lease."""

    def __init__(self, message, owner=None):
        super().__init__(message)
        self.owner = owner or {}
