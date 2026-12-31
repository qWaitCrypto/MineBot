"""Classify a decision from observed facts and resolve its model route.

The classifier uses the intent kind, lifecycle state, mode and settled
epoch facts. The route selects a provider, effort and context profile.
Tool availability, schemas and game strategy stay outside this policy.

Every class defaults to the primary provider, that provider's default
effort and the full context profile. Missing routes use the same default.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping

from minebot.brain.lifecycle import LifecycleState
from minebot.brain.modes import ModeReduction


class DecisionContext(str, Enum):
    """Closed set of turn classes; precedence is the declaration order."""

    BOUNDARY = "boundary"
    RECOVERY = "recovery"
    MOBILITY = "mobility"
    MAINTENANCE = "maintenance"
    SOCIAL = "social"
    NORMAL = "normal"


@dataclass(frozen=True)
class RouteSpec:
    """How one decision context is deliberated.

    ``model`` is a logical provider name (``"primary"`` / ``"fast"`` /
    ``"judge"`` ...), resolved by ``ModelProviderRegistry`` at the binding
    ring. ``effort`` overrides reasoning effort (``None`` = provider
    default). ``context_profile`` names the context compilation profile.
    """

    model: str
    effort: str | None
    context_profile: str


RoutingPolicy = Mapping[DecisionContext, RouteSpec]

# Every context starts on the primary route.
DEFAULT_ROUTE = RouteSpec(model="primary", effort=None, context_profile="full")
DEFAULT_ROUTING_POLICY: RoutingPolicy = MappingProxyType(
    {context: DEFAULT_ROUTE for context in DecisionContext}
)

# WorkIntent kinds (string values of app-layer WorkIntentKind; brain/ imports
# only contract + siblings, so the coupling is by value, guarded by tests).
_BOUNDARY_INTENTS = frozenset({"task_boundary"})
_RECOVERY_INTENTS = frozenset({"recovery_reconcile"})
_MAINTENANCE_INTENTS = frozenset({"maintenance"})
_SOCIAL_INTENTS = frozenset({"message"})

# Typed fact key an epoch settlement may carry to force the recovery class.
BODY_RECOVERY_FACT_KEY = "body_recovery_required"


def decision_context(
    *,
    intent_kind: str | None,
    lifecycle_state: LifecycleState,
    mode_facts: ModeReduction | None = None,
    last_epoch_facts: Mapping[str, object] | None = None,
    has_durable_goal: bool = False,
) -> DecisionContext:
    """Classify one turn from deterministic facts (first match wins).

    Precedence:

    1. ``boundary`` — the turn exists to author a checkpoint/continuation
       disposition (``task_boundary`` intent).
    2. ``recovery`` — lifecycle is RECOVERING, a recovery-reconcile intent,
       the mode reduction reports the death stance, or the previous epoch
       settled with the typed body-recovery fact.
    3. ``mobility`` — the mode reduction currently reports the typed
       mobility terminal window from the mode reducer.
    4. ``maintenance`` — reflection/distillation maintenance intents.
    5. ``social`` — an ordinary conversational turn with no durable goal.
    6. ``normal`` — default active-goal turn.
    """

    kind = str(intent_kind or "").strip().lower()
    situational = mode_facts.profile.situational if mode_facts is not None else None

    if kind in _BOUNDARY_INTENTS:
        return DecisionContext.BOUNDARY
    if (
        lifecycle_state is LifecycleState.RECOVERING
        or kind in _RECOVERY_INTENTS
        or situational == "death"
        or _epoch_requires_body_recovery(last_epoch_facts)
    ):
        return DecisionContext.RECOVERY
    if situational == "mobility":
        return DecisionContext.MOBILITY
    if kind in _MAINTENANCE_INTENTS:
        return DecisionContext.MAINTENANCE
    if kind in _SOCIAL_INTENTS and not has_durable_goal:
        return DecisionContext.SOCIAL
    return DecisionContext.NORMAL


def resolve_route(policy: RoutingPolicy, context: DecisionContext) -> RouteSpec:
    """Resolve a context's route, failing closed to the primary default.

    A missing class never degrades silently to a weaker model: absence maps
    to ``DEFAULT_ROUTE`` (primary / provider-default effort / full context).
    The caller records any fallback in the trace.
    """

    return policy.get(context, DEFAULT_ROUTE)


def _epoch_requires_body_recovery(facts: Mapping[str, object] | None) -> bool:
    return bool(facts) and facts.get(BODY_RECOVERY_FACT_KEY) is True


__all__ = [
    "BODY_RECOVERY_FACT_KEY",
    "DEFAULT_ROUTE",
    "DEFAULT_ROUTING_POLICY",
    "DecisionContext",
    "RouteSpec",
    "RoutingPolicy",
    "decision_context",
    "resolve_route",
]
