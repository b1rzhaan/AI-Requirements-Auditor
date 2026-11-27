class AuditError(Exception):
    """An audit failure whose message is safe to display."""


class InputError(AuditError):
    """Unsupported, invalid or unreadable input."""


class ConfigurationError(AuditError):
    """Missing or invalid configuration."""


class PolicyError(AuditError):
    """The input is not permitted for external processing."""


class ProviderError(AuditError):
    """The model request failed or returned unusable data."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code
