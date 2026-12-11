class ServiceError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class VolumeError(Exception):
    """A durable volume could not be opened safely."""
