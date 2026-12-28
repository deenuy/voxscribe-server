"""The connectors a person can set up, and why one is not available (VOX-TLS-015, 018 to 020, 023)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Needs = Literal["account_and_password", "api_key", "consent"]

# Why a connector is not available.
PRODUCT = "product"              # this product never uses connectors that leave the device
NOT_CONFIRMED = "not_confirmed"  # waits on a decision or a check before it is offered
NO_PROVIDER = "no_provider"      # no provider has been chosen
NO_KEY = "no_key"                # no billing-enabled key has been arranged


@dataclass(frozen=True)
class Connector:
    id: str
    needs: Needs
    unavailable: str | None = None   # None: a secret can be stored for it


CONNECTORS: tuple[Connector, ...] = (
    Connector("icloud_calendar", "account_and_password"),
    Connector("icloud_reminders", "account_and_password", NOT_CONFIRMED),
    Connector("google_gmail", "consent", NOT_CONFIRMED),
    Connector("google_calendar", "consent", NOT_CONFIRMED),
    Connector("google_maps", "api_key", NO_KEY),
    Connector("weather", "api_key", NO_PROVIDER),
    Connector("langfuse", "account_and_password"),      # the trace viewer, on this machine (VOX-OBS-003)
    Connector("books", "api_key"),       # Bookhound's own connector, on this machine (VOX-TLS-016)
)


def find(connector_id: str) -> Connector | None:
    return next((c for c in CONNECTORS if c.id == connector_id), None)
