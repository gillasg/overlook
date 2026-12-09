"""Exit codes and the CLI error type shared by all Overlook CLI modules."""

from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_SERVICE_UNAVAILABLE = 3
EXIT_NOT_FOUND = 4
EXIT_REFUSED = 5


class CliError(Exception):
    """An error that maps to one documented process exit code."""

    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.message = message
        self.code = code


def usage(message: str) -> CliError:
    return CliError(message, EXIT_USAGE)


def service_unavailable(message: str) -> CliError:
    return CliError(message, EXIT_SERVICE_UNAVAILABLE)


def not_found(message: str) -> CliError:
    return CliError(message, EXIT_NOT_FOUND)


def refused(message: str) -> CliError:
    return CliError(message, EXIT_REFUSED)
