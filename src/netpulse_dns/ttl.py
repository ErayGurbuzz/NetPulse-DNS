"""TTL strategies are independent of backend selection."""
from dataclasses import dataclass
from typing import Protocol

from .policies import Decision, SelectionContext


class TTLStrategy(Protocol):
    def ttl_for(self, ctx: SelectionContext, decision: Decision) -> int: ...


@dataclass(frozen=True)
class FixedTTL:
    seconds: int

    def ttl_for(self, ctx: SelectionContext, decision: Decision) -> int:
        return self.seconds
