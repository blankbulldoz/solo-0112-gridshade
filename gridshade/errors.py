class ServiceError(Exception):
    def __init__(self, status, code, message, detail=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail or {}


class VolumeError(Exception):
    """A durable volume could not be opened safely."""
