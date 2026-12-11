class ServiceError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = dict(details or {})


class VolumeError(Exception):
    """A durable volume could not be opened safely."""
