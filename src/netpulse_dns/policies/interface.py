"""Uniform routing contract, independent of DNS packet encoding."""
from dataclasses import dataclass, field
from typing import Mapping, Protocol, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from ..config import Backend
    from ..prober import BackendSnapshot, ProbeRound


@dataclass(frozen=True)
class SelectionContext:
    candidates: Sequence['Backend']
    snapshots: Mapping[str, 'BackendSnapshot']
    now: float
    name: str = ''
    client: str = 'unknown'
    rounds: Sequence['ProbeRound'] = ()


@dataclass(frozen=True)
class Decision:
    backend_id: str | None
    ttl: int | None = None
    reason: str = ''
    meta: Mapping[str, object] = field(default_factory=dict)


class RoutingPolicy(Protocol):
    def select(self, ctx: SelectionContext) -> Decision: ...
