"""Small provider-neutral delivery boundary; standard library only."""

from typing import Protocol, TypedDict

SEVERITIES = ("debug", "info", "warning", "error", "critical")


class Presentation(TypedDict):
    """Rendered content and semantic severity, not a transport wire format."""

    title: str
    body: str
    severity: str


def validate_presentation(value):
    """Validate persisted neutral content before attempting transport."""
    if (not isinstance(value, dict) or set(value) != {"title", "body", "severity"}
            or not isinstance(value["title"], str) or not value["title"]
            or not isinstance(value["body"], str) or not value["body"]
            or value["severity"] not in SEVERITIES):
        raise ValueError("invalid notification presentation")
    return value


class ProviderAcceptanceUnknown(ValueError):
    """An adapter returned a value instead of the required None acceptance."""


def require_acceptance(response):
    if response is not None:
        raise ProviderAcceptanceUnknown("notification provider outcome unknown")


class DeliveryProvider(Protocol):
    """Single attempt: return only on provider acceptance; raise otherwise.

    Implementations must use bounded I/O, protect credentials, and avoid
    internal retries. The scheduler owns durable retry/backoff. Acceptance
    does not establish device receipt or exactly-once delivery.
    """

    def send(self, presentation: Presentation) -> None:
        ...
