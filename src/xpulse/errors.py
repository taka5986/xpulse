"""Errors raised by xpulse. Messages are safe to print; they must not include tokens."""


class XPulseError(Exception):
    """A problem the user can fix or retry."""


class AuthError(XPulseError):
    """Sign-in, token, or local secret-store failure."""


class ApiError(XPulseError):
    """The X API returned an error or could not be reached."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimitError(ApiError):
    """The API asked us to wait longer than xpulse will sleep in one run."""
