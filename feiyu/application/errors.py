class ModelError(Exception):
    """A provider error safe to show in the console."""


class TransientModelError(ModelError):
    """A retryable model provider error, optionally with a retry delay."""

    def __init__(self, message: str, retry_after: float = 0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after))
