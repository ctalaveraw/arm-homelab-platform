"""Small provider-neutral delivery boundary; standard library only."""

from typing import Protocol, TypedDict


class Presentation(TypedDict):
    """Rendered content and semantic severity, not a transport wire format."""

    title: str
    body: str
    severity: str


class DeliveryProvider(Protocol):
    """Single attempt: return only on provider acceptance; raise otherwise.

    Implementations must use bounded I/O, protect credentials, and avoid
    internal retries. The scheduler owns durable retry/backoff. Acceptance
    does not establish device receipt or exactly-once delivery.
    """

    def send(self, presentation: Presentation) -> None:
        ...
