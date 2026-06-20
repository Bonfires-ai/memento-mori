from __future__ import annotations

from typing import Any, Literal, NotRequired, Protocol, TypedDict


class StatePrimitive(TypedDict):
    substrate: Literal["transactional", "memory", "chain"]
    op: Literal[
        "set_attr",
        "move_entity",
        "transfer_item",
        "link",
        "unlink",
        "ingest_episode",
        "chain_kill",
        "chain_transfer",
        "deal_damage",
    ]
    args: dict[
        str, Any
    ]  # "$role" / "$computed_hp" refs, "@episode_template", or literals (§4.4)
    if_condition: (
        str | None
    )  # None, or a key into the closed CONDITIONS dict (§4.4). NO expression parser, NO eval, NO LLM.


RoleTag = Literal["agent", "patient", "instrument", "location"]

# ---------------------------------------------------------------------------
# Card-layer types (Task 1: card schema)
# ---------------------------------------------------------------------------

CardType = Literal["action", "instant", "permanent"]
Trigger = Literal["lexical", "identity", "state"]


class StateCondition(TypedDict):
    field: str
    cmp: Literal["lt", "lte", "gt", "gte", "eq", "has_label"]
    value: Any


class CostOp(TypedDict):
    kind: Literal["pay_hp", "consume_item", "pay_resource"]
    args: dict[str, Any]


class Modifier(TypedDict):
    modifies: str
    op: Literal["set", "add", "mul"]
    value: float
    applies_to: list[str]


class SemanticFrame(TypedDict):
    predicate: str  # from kernel comprehension: "move" | "attack" | "take"
    roles: dict[str, str]  # role label → entity UUID (resolved)
    confidence: float  # 0.0–1.0
    raw_text: str


class SelectionRestriction(TypedDict):
    role: str
    required_labels: list[str]  # entity must carry ALL of these
    forbidden_labels: list[str]  # entity must carry NONE of these


class CxnDef(TypedDict):
    name: str  # "MOVE" | "ATTACK" | "TAKE"
    predicate: str  # frame predicate this cxn matches
    mcp_tool_name: str  # "mm_move" | "mm_attack" | "mm_take"
    description: str  # MCP tool docstring (agent-facing)
    semantic_roles: list[str]  # ordered roles → MCP tool params
    restrictions: list[SelectionRestriction]
    guards: list[str]  # named runtime predicates (e.g. "exit_exists")
    chain_mirror: bool  # whether the cxn fires chain primitives
    effect_template: list[StatePrimitive]
    episode_template: str  # f-string over role labels + computed values
    # Card-layer fields (NotRequired — filled by normalize_card)
    construct_id: NotRequired[str]  # e.g. "mm.move.v1"
    card_type: NotRequired[CardType]  # "action" | "instant" | "permanent"
    trigger: NotRequired[Trigger]  # "lexical" | "identity" | "state"
    state_condition: NotRequired[StateCondition]  # only for trigger="state"
    cost: NotRequired[list[CostOp]]  # cost ops required before effect fires
    unlocks: NotRequired[list[str]]  # tool names this card unlocks
    modifiers: NotRequired[list[Modifier]]  # passive modifiers


class MatchedCxn(TypedDict):
    cxn: CxnDef
    bound_roles: dict[str, str]  # role label → UUID, fully resolved


class StateDelta(TypedDict):
    op: str
    target_uuid: str
    field: str
    before: Any
    after: Any


class EpisodeIn(TypedDict):
    bonfire_id: str
    actor_id: str
    content: str
    metadata: dict[str, Any]


class ExecutionContext(TypedDict):
    bound_roles: dict[str, str]  # role label → UUID
    entities: dict[str, dict[str, Any]]  # UUID → loaded entity doc
    transients: dict[str, Any]  # computed_hp, damage, etc.
    world_tick: int


class ConstructionError(Exception):
    """Typed failure from binding/guard/transactional phases (see spec §7.4 prefixes)."""


class ComprehendError(Exception):
    """Domain exception raised by ComprehensionClient on non-200 responses.

    Never wraps HTTPException; callers inspect .status_code when set.
    """

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class FrameRole(TypedDict):
    role: str  # "agent" | "patient" | "instrument" | "location"
    filler: str  # surface span verbatim from kernel, e.g. "the goblin"


class ComprehendedFrame(TypedDict):
    """Raw comprehend output — surface spans, not yet resolved to UUIDs."""

    predicate: str
    roles: list[FrameRole]
    matched: bool
    raw_text: str


class TurnOutcome(TypedDict):
    status: str  # "executed" | "clarify"
    update: dict[str, Any] | None
    message: str | None
    reason: (
        str | None
    )  # "no_match"|"unknown_predicate"|"unresolved_role:<r>"|"ambiguous_role:<r>"


class ResolutionFailure(TypedDict):
    reason: str  # "unresolved_role:<r>" | "ambiguous_role:<r>"


class Constructicon(Protocol):
    def match(self, frame: SemanticFrame) -> MatchedCxn | None: ...

    def all_cxns(self) -> list[CxnDef]: ...
