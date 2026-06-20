# Construction-Card Model — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development (recommended) or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax. Spec: `memento-mori/docs/superpowers/specs/2026-06-20-mmori-construction-card-model-design.md`.

## Context

The mmori construction-control system already treats a `cxn` as form→meaning→effect, and the `EffectExecutor` already interprets `effect_template: list[StatePrimitive]` and derives ATTACK damage via transients. The spec reframes the cxn as a **card** — a declarative bundle of *activation / cost / effect / type* that **composes** with trait cards (race/class = `identity`) and status cards (low-HP = `state`) — and adds the gateway **unlock loop** (per-turn activation set gates the structured tools). This plan delivers the **card runtime + a 6-card seed** entirely additively: nothing in the 349-test Day-1 effect path is rewritten. The kernel "identity DAG" that *populates* the active set is a decoupled dependency; this slice injects construct_ids directly in tests.

**Goal:** Cards (`CxnDef` extended) with a cost/effect interpreter, identity+state modifier composition, and the gateway activation store + push endpoint + `_check_tool_access` gate + `POST /v1/tools/{tool}` REST facade — proven end-to-end with `MOVE`/`ATTACK`/`TAKE`/`LIGHTNING_BOLT`/`STRONG`/`BLOODIED`.

**Architecture:** Additive only. Engine: a `deal_damage` `StatePrimitive` op, a Phase-0 cost step, and a modifier-resolution step folding active-set + state-conditioned modifiers into the damage transient; `execute()` gains a keyword-only `active_construct_ids` param. Gateway: in-process `ActivationStore`, JWT-gated activation-push endpoint, `_check_tool_access` activation gate, REST facade over existing handlers.

**Tech Stack:** Python; engine pure (`InMemoryStateRepository`, pytest `asyncio_mode=auto`); gateway FastAPI + FastMCP + HS256 JWT (`gateway.engine_auth`), pytest with explicit `@pytest.mark.asyncio`.

## Global Constraints

- **UUIDs only, never names** for entity identity.
- **Repo root** `/home/at0x/Vaults/Bonfires/memento-mori`, two packages `engine/` and `gateway/`. Branch `cxn/card-model` off the current `agent-runtime/integration-docs` tip (where the spec lives).
- **Engine tests:** `cd engine && PYTHONPATH=src python -m pytest tests/unit/<f> -v` (asyncio auto — no decorator). **Gateway tests:** `cd gateway && PYTHONPATH=src python -m pytest tests/<f> -v` (async tests need `@pytest.mark.asyncio`). Full engine 349 needs `pip install -e ".[dev]"`; the targeted commands below run without it.
- **Additive discipline:** never change an existing `StatePrimitive` op branch, the ATTACK damage path, or `execute()`'s existing positional params. New `execute()` param is keyword-only with default `None`. Existing suites stay green.
- **Stable error markers** (string-prefix, both transports): `identity_missing:`, `capability_missing:`, `activation_required:`, `cost_unpayable:<reason>`, `identity_mismatch`.
- **Commit trailer EXACTLY:** `Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>`. Stage only touched files (never `git add -A`).
- TDD: failing test → see it fail → minimal impl → see it pass → commit.

## Verified interfaces (reuse — do not re-derive)

```python
# engine/src/memento/cxn/types.py
# StatePrimitive.op Literal = set_attr | move_entity | transfer_item | link | unlink
#                            | ingest_episode | chain_kill | chain_transfer   (ADD: deal_damage)
# CxnDef keys: name, predicate, mcp_tool_name, description, semantic_roles,
#              restrictions, guards, chain_mirror, effect_template, episode_template
# ExecutionContext: bound_roles, entities{uuid:doc}, transients{computed_hp,damage,...}, world_tick

# engine/src/memento/cxn/executor.py
async def execute(self, cxn, caller_id, bindings) -> dict          # ADD kw-only active_construct_ids=None
def _phase1_5_transients(self, cxn, roles, docs) -> ExecutionContext   # keyed on cxn["name"]=="ATTACK"
async def _apply_transactional(self, prim, roles, ctx) -> tuple[StateDelta, dict]   # dispatch on prim["op"]
async def _compensate(self, applied) -> None
# arithmetic.damage(weapon:int, strength:int, armor:int)->int ; arithmetic.clamp_hp(current:int, dmg:int)->int

# engine/src/memento/state/repository.py (StateRepository, all async)
async def get_entity(uuid)->EntityDoc|None ; set_attr(uuid,field,value)->EntityDoc
async def transfer_item(item_uuid, from_uuid, to_uuid, to_location_uuid=None)->ItemDoc
# agent doc: attrs["hp"], attrs["inventory"](list[str] uuids), attrs["strength"/"armor"], is_dead, location_uuid
# InMemoryStateRepository(): .seed_entity(doc), .seed_item(doc)
# engine/tests/fixtures.py: KAEL, GOBLIN, IRON_SWORD, SCROLL, ASH_MARKET, RIVER_GATE, BONFIRE_ID
# engine/tests/unit/test_executor.py: _world(), _executor(repo,chain)->(ex,mem), RecordingChainMirror

# gateway/src/gateway/mcp_server.py
_current_identity: ContextVar[str|None]              # JWT sub, set by _BearerAuthMiddleware (/mcp only)
async def _check_tool_access(tool_name)->str         # identity → check_tool_access → returns entity_id
def build_mcp_app(ws_hub, bridge, narrator_registry)->ASGIApp
# gateway/src/gateway/cxn_tools.py: register_cxn_tools(mcp, ws_hub, repo, mirror, memory) ; register_mm_act(...)
# gateway/src/gateway/engine_auth.py: sign_jwt(sub,*,type,ttl_seconds,extra_claims=None) ;
#   identity_from_authorization(auth)->claims|None ; check_tool_access(npc_id,tool)->None (raises HTTPException 403)
# gateway/src/gateway/app.py: app.include_router(<router>, prefix="/api")   (outer app has NO bearer middleware)
# gateway/tests/test_mcp_server.py: _jwt_env autouse (monkeypatch JWT_SECRET), test_jwt fixture, _with_identity ctx
```

---

## Task 1: Card schema + 6-card seed  [engine]

Extend `CxnDef` into a card and seed the registry. No executor behavior yet — this task is the data model + its validation.

**Files:** Modify `engine/src/memento/cxn/types.py`, `engine/src/memento/cxn/definitions.py`; Create `engine/src/memento/cxn/card.py`; Test `engine/tests/unit/test_card_schema.py`.

**Interfaces produced:**
```python
# types.py
CardType = Literal["action", "instant", "permanent"]
Trigger  = Literal["lexical", "identity", "state"]
class StateCondition(TypedDict): field: str; cmp: Literal["lt","lte","gt","gte","eq","has_label"]; value: Any
class CostOp(TypedDict):  kind: Literal["pay_hp","consume_item","pay_resource"]; args: dict[str, Any]
class Modifier(TypedDict): modifies: str; op: Literal["set","add","mul"]; value: float; applies_to: list[str]
# CxnDef gains NotRequired: construct_id, card_type, trigger, state_condition, cost, unlocks, modifiers
# card.py
def normalize_card(cxn: CxnDef) -> CxnDef          # fills defaults; idempotent
def unlock_index(registry: dict[str, CxnDef]) -> dict[str, set[str]]   # construct_id -> {tool names}
```

- [ ] **Step 1 — Failing schema test.** Create `engine/tests/unit/test_card_schema.py`:
```python
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
from memento.cxn.card import normalize_card, unlock_index

def test_existing_verbs_have_construct_ids():
    reg = CONSTRUCTION_REGISTRY
    assert reg["MOVE"]["construct_id"] == "mm.move.v1"
    assert reg["ATTACK"]["construct_id"] == "mm.attack.v1"
    assert reg["TAKE"]["construct_id"] == "mm.take.v1"

def test_normalize_fills_defaults():
    card = normalize_card({"name": "X", "predicate": "x", "mcp_tool_name": "mm_x",
                           "description": "", "semantic_roles": [], "restrictions": [],
                           "guards": [], "chain_mirror": False, "effect_template": [],
                           "episode_template": ""})
    assert card["card_type"] == "action"
    assert card["trigger"] == "lexical"
    assert card["cost"] == []
    assert card["unlocks"] == ["mm_x"]      # defaults to own tool
    assert card["modifiers"] == []

def test_registry_has_six_cards_incl_modifiers():
    reg = CONSTRUCTION_REGISTRY
    assert set(reg) == {"MOVE", "ATTACK", "TAKE", "LIGHTNING_BOLT", "STRONG", "BLOODIED"}
    assert reg["LIGHTNING_BOLT"]["card_type"] == "instant"
    assert reg["LIGHTNING_BOLT"]["cost"] == [{"kind": "consume_item", "args": {"item_kind": "spark_reagent"}}]
    assert reg["STRONG"]["trigger"] == "identity"
    assert reg["BLOODIED"]["trigger"] == "state"
    assert reg["BLOODIED"]["state_condition"] == {"field": "hp", "cmp": "lte", "value": 3}
    # modifier cards are not action tools
    assert reg["STRONG"]["mcp_tool_name"] == ""
    assert reg["STRONG"]["modifiers"][0] == {"modifies": "damage", "op": "add", "value": 2, "applies_to": ["attack"]}

def test_unlock_index_maps_construct_to_tools():
    idx = unlock_index(CONSTRUCTION_REGISTRY)
    assert idx["mm.attack.v1"] == {"mm_attack"}
    assert idx["mm.lightning_bolt.v1"] == {"mm_bolt"}
    assert "mm.trait.strong.v1" not in idx or idx["mm.trait.strong.v1"] == set()
```

- [ ] **Step 2 — Run, expect fail.** `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_card_schema.py -v` → ImportError / KeyError.

- [ ] **Step 3 — Types.** In `types.py` add the `CardType`/`Trigger`/`StateCondition`/`CostOp`/`Modifier` definitions above (import `NotRequired` from `typing`). Add the new op to `StatePrimitive.op`: append `"deal_damage"` to the Literal. Add the `NotRequired` keys to `CxnDef` (`construct_id`, `card_type`, `trigger`, `state_condition`, `cost`, `unlocks`, `modifiers`).

- [ ] **Step 4 — `card.py` helpers.** Create `engine/src/memento/cxn/card.py`:
```python
from __future__ import annotations
from memento.cxn.types import CxnDef

def normalize_card(cxn: CxnDef) -> CxnDef:
    """Fill card-layer defaults; idempotent. Does not mutate the input."""
    c = dict(cxn)
    c.setdefault("card_type", "action")
    c.setdefault("trigger", "lexical")
    c.setdefault("cost", [])
    c.setdefault("modifiers", [])
    c.setdefault("unlocks", [c["mcp_tool_name"]] if c.get("mcp_tool_name") else [])
    return c  # type: ignore[return-value]

def unlock_index(registry: dict[str, CxnDef]) -> dict[str, set[str]]:
    """construct_id -> set of tool names it unlocks (empty for modifier cards)."""
    out: dict[str, set[str]] = {}
    for card in registry.values():
        cid = card.get("construct_id")
        if not cid:
            continue
        out[cid] = set(card.get("unlocks", []) or [])
    return out
```

- [ ] **Step 5 — Seed definitions.** In `definitions.py`:
  - Add `construct_id` (`mm.move.v1`/`mm.attack.v1`/`mm.take.v1`), `card_type:"action"`, `cost:[]`, `unlocks:[<own tool>]` to `MOVE_CXN`/`ATTACK_CXN`/`TAKE_CXN`.
  - Add `LIGHTNING_BOLT_CXN` (`construct_id:"mm.lightning_bolt.v1"`, `mcp_tool_name:"mm_bolt"`, `card_type:"instant"`, `predicate:"bolt"`, `semantic_roles:["agent","patient"]`, `cost:[{"kind":"consume_item","args":{"item_kind":"spark_reagent"}}]`, `effect_template:[{"substrate":"transactional","op":"deal_damage","args":{"target":"$patient","amount":3},"if_condition":None}]`, `unlocks:["mm_bolt"]`, plus existing-shape empties for `restrictions/guards`, `chain_mirror:False`, `episode_template:"{agent} blasts {patient} with lightning for 3 damage."`).
  - Add modifier cards `STRONG_CXN` and `BLOODIED_CXN` using `normalize_card`-friendly empties (`mcp_tool_name:""`, `semantic_roles:[]`, `effect_template:[]`, `guards:[]`, `restrictions:[]`, `chain_mirror:False`, `episode_template:""`, `description:""`, `predicate:""`):
    - `STRONG_CXN`: `construct_id:"mm.trait.strong.v1"`, `name:"STRONG"`, `card_type:"permanent"`, `trigger:"identity"`, `modifiers:[{"modifies":"damage","op":"add","value":2,"applies_to":["attack"]}]`.
    - `BLOODIED_CXN`: `construct_id:"mm.status.bloodied.v1"`, `name:"BLOODIED"`, `card_type:"permanent"`, `trigger:"state"`, `state_condition:{"field":"hp","cmp":"lte","value":3}`, `modifiers:[{"modifies":"damage","op":"add","value":2,"applies_to":["attack"]}]`.
  - Wrap every registry value in `normalize_card(...)` when building `CONSTRUCTION_REGISTRY` (so defaults are applied centrally) and add the three new entries. Keep the existing import-time `_validate_conditions()` call — `deal_damage` carries `if_condition:None`, so it does not need a new `CONDITIONS` key.

- [ ] **Step 6 — Run, expect pass.** `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_card_schema.py tests/unit/test_constructicon.py -v` (the second confirms registry/import still valid).

- [ ] **Step 7 — Commit.** `feat(cxn): card schema + 6-card seed (declarative cost/effect/modifier fields)`.

---

## Task 2: `deal_damage` op + Phase-0 cost  [engine]

Make `LIGHTNING_BOLT` playable: a `deal_damage` transactional op (literal or `$transient` amount) and a Phase-0 cost step inside the all-or-nothing transaction.

**Files:** Modify `engine/src/memento/cxn/executor.py`; Test `engine/tests/unit/test_card_play.py`.

**Interfaces produced:** `deal_damage` op in `_apply_transactional`; `_phase0_cost(cxn, roles, docs)` paying `cost` ops with compensation merged into the transactional `applied` list.

- [ ] **Step 1 — Failing tests.** Create `engine/tests/unit/test_card_play.py` (mirror `test_executor.py:_world`/`_executor`/`RecordingChainMirror`; add a `spark_reagent` item to the agent's inventory in a local `_world_with_reagent()`):
```python
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
# reuse helpers from test_executor by import or copy _world()/_executor()/RecordingChainMirror

async def test_bolt_deals_three_and_consumes_reagent():
    repo = _world_with_reagent()        # KAEL has REAGENT in attrs.inventory; GOBLIN hp=9
    ex, mem = _executor(repo, RecordingChainMirror())
    update = await ex.execute(CONSTRUCTION_REGISTRY["LIGHTNING_BOLT"],
                              caller_id=KAEL, bindings={"patient": GOBLIN})
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 6                       # 9 - 3
    kael = await repo.get_entity(KAEL)
    assert REAGENT not in kael["attrs"]["inventory"]        # cost paid

async def test_bolt_without_reagent_is_cost_unpayable_no_state_change():
    repo = _world()                                          # KAEL has NO reagent
    ex, _ = _executor(repo, RecordingChainMirror())
    import pytest
    from memento.cxn.types import ConstructionError
    with pytest.raises(ConstructionError) as ei:
        await ex.execute(CONSTRUCTION_REGISTRY["LIGHTNING_BOLT"], caller_id=KAEL, bindings={"patient": GOBLIN})
    assert str(ei.value).startswith("cost_unpayable:")
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9                        # untouched
```

- [ ] **Step 2 — Run, expect fail.** `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_card_play.py -v` → unknown op `deal_damage` / cost not paid.

- [ ] **Step 3 — `deal_damage` op.** In `_apply_transactional` add a branch (mirroring the `set_attr` branch + its compensation shape):
```python
if op == "deal_damage":
    target = roles[prim["args"]["target"].lstrip("$")]
    amt = prim["args"]["amount"]
    amount = ctx["transients"][amt.lstrip("$")] if isinstance(amt, str) else int(amt)
    cur = int(ctx["entities"][target]["attrs"].get("hp", 0))
    new_hp = arithmetic.clamp_hp(cur, amount)
    await self._repo.set_attr(target, "hp", new_hp)
    delta = StateDelta(op="deal_damage", target_uuid=target, field="hp", before=cur, after=new_hp)
    comp = {"op": "set_attr", "uuid": target, "field": "hp", "value": cur}
    return delta, comp
```
The `deal_damage` target must be in `ctx["entities"]` — it is, since `patient` is a bound role (Phase 1 loads bound-role docs). No `_compensate` change needed: the compensation dict uses the existing `set_attr` reversal already handled there.

- [ ] **Step 4 — Phase-0 cost.** Add `_phase0_cost` and call it at the START of `_phase2_transactional`, prepending its `applied` records so any later failure rolls cost back:
```python
async def _phase0_cost(self, cxn, roles, docs):
    """Returns list[(StateDelta, comp)] for paid costs. Raises ConstructionError('cost_unpayable:..') with nothing applied."""
    applied = []
    agent = roles["agent"]
    agent_doc = docs.get(agent) or await self._repo.get_entity(agent)
    for c in cxn.get("cost", []) or []:
        if c["kind"] == "consume_item":
            kind = c["args"]["item_kind"]
            inv = agent_doc.get("attrs", {}).get("inventory", [])
            item = next((i for i in inv if (await self._repo.get_entity(i) or {}).get("attrs", {}).get("item_kind") == kind), None)
            if item is None:
                raise ConstructionError(f"cost_unpayable:no_item:{kind}")
            await self._repo.transfer_item(item, from_uuid=agent, to_uuid=None, to_location_uuid=None)
            applied.append((StateDelta(op="consume_item", target_uuid=item, field="owner", before=agent, after=None),
                            {"op": "transfer_item", "item": item, "to_uuid": agent}))
        elif c["kind"] == "pay_hp":
            amt = int(c["args"]["amount"]); cur = int(agent_doc.get("attrs", {}).get("hp", 0))
            if cur - amt <= 0:
                raise ConstructionError("cost_unpayable:insufficient_hp")
            await self._repo.set_attr(agent, "hp", cur - amt)
            applied.append((StateDelta(op="set_attr", target_uuid=agent, field="hp", before=cur, after=cur - amt),
                            {"op": "set_attr", "uuid": agent, "field": "hp", "value": cur}))
    return applied
```
In `_phase2_transactional`, call `cost_applied = await self._phase0_cost(cxn, roles, ctx... )`; seed `applied = [comp for _, comp in cost_applied]` and `deltas = [d for d, _ in cost_applied]` BEFORE the effect loop, so `_compensate(applied)` already covers cost. Add a `_compensate` case for the `transfer_item`-with-`to_uuid` restore if not already reversible (it is: `transfer_item(item, from_uuid=None, to_uuid=agent)`).

- [ ] **Step 5 — Run, expect pass.** `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_card_play.py tests/unit/test_executor.py -v` (the second proves ATTACK/MOVE/TAKE still green — additive discipline).

- [ ] **Step 6 — Commit.** `feat(cxn): deal_damage op + Phase-0 cost (Lightning Bolt playable)`.

---

## Task 3: Modifier resolution (identity + state)  [engine]

`execute()` gains a keyword-only `active_construct_ids`; `_phase1_5_transients` folds identity-trait modifiers (from the active set) and state-status modifiers (state-conditioned cards) into `transients["damage"]` before `computed_hp` is derived.

**Files:** Modify `engine/src/memento/cxn/executor.py`, `engine/src/memento/cxn/card.py`; Test `engine/tests/unit/test_modifiers.py`.

**Interfaces produced:**
```python
async def execute(self, cxn, caller_id, bindings, *, active_construct_ids: list[str] | None = None) -> dict
# card.py
def resolve_modifiers(predicate: str, agent_doc: dict, active_construct_ids: list[str],
                      registry: dict[str, CxnDef]) -> dict[str, float]   # param -> net delta to apply
```

- [ ] **Step 1 — Failing tests.** Create `engine/tests/unit/test_modifiers.py`:
```python
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
STRONG = "mm.trait.strong.v1"

async def test_strong_identity_adds_two_to_attack():
    repo = _world()                                   # GOBLIN hp=9, base attack dmg=9 (kills)
    ex, _ = _executor(repo, RecordingChainMirror())
    # weaken goblin so base dmg < lethal to observe the +2: give goblin hp=20, armor that makes base dmg 7
    repo = _world_goblin_hp(20)                       # helper: base ATTACK dmg = 9 → hp 11; with STRONG → 9+2=11 → hp 9
    ex, _ = _executor(repo, RecordingChainMirror())
    await ex.execute(CONSTRUCTION_REGISTRY["ATTACK"], caller_id=KAEL,
                     bindings={"patient": GOBLIN, "instrument": IRON_SWORD},
                     active_construct_ids=[STRONG])
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9                 # 20 - (9+2)

async def test_no_modifier_without_strong():
    repo = _world_goblin_hp(20)
    ex, _ = _executor(repo, RecordingChainMirror())
    await ex.execute(CONSTRUCTION_REGISTRY["ATTACK"], caller_id=KAEL,
                     bindings={"patient": GOBLIN, "instrument": IRON_SWORD})   # no active ids
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 11                # 20 - 9

async def test_bloodied_state_applies_only_at_low_hp():
    # KAEL (attacker) at hp<=3 → BLOODIED fires (state-conditioned on the AGENT), +2 dmg
    repo = _world_goblin_hp(20); await repo.set_attr(KAEL, "hp", 3)
    ex, _ = _executor(repo, RecordingChainMirror())
    await ex.execute(CONSTRUCTION_REGISTRY["ATTACK"], caller_id=KAEL,
                     bindings={"patient": GOBLIN, "instrument": IRON_SWORD})
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9                 # 20 - (9+2): BLOODIED auto-applies from state
```
(Add the small `_world_goblin_hp(hp)` helper that seeds GOBLIN with the given hp; reuse KAEL/IRON_SWORD.)

- [ ] **Step 2 — Run, expect fail.** `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_modifiers.py -v` → `execute()` has no `active_construct_ids` / no modifier effect.

- [ ] **Step 3 — `resolve_modifiers`.** In `card.py`:
```python
def _holds(cond, agent_doc):
    val = agent_doc.get("attrs", {}).get(cond["field"]) if cond["field"] != "labels" else agent_doc.get("labels", [])
    c, t = cond["cmp"], cond["value"]
    if c == "lte": return val is not None and val <= t
    if c == "lt":  return val is not None and val < t
    if c == "gte": return val is not None and val >= t
    if c == "gt":  return val is not None and val > t
    if c == "eq":  return val == t
    if c == "has_label": return t in (agent_doc.get("labels", []) or [])
    return False

def resolve_modifiers(predicate, agent_doc, active_construct_ids, registry):
    cards = [registry[c["construct_id"]] for c in registry.values()
             if c.get("construct_id") in set(active_construct_ids or [])]
    cards += [c for c in registry.values()
              if c.get("trigger") == "state" and _holds(c.get("state_condition", {}), agent_doc)]
    deltas: dict[str, float] = {}
    for card in cards:
        for m in card.get("modifiers", []) or []:
            if predicate in m["applies_to"]:
                deltas[m["modifies"]] = deltas.get(m["modifies"], 0.0) + (m["value"] if m["op"] == "add" else 0.0)
                # 'set'/'mul' deferred (spec §5 layer-ordering deferred); 'add' only this slice
    return deltas
```

- [ ] **Step 4 — Thread into the executor.** Change `execute` signature to add `*, active_construct_ids=None`; stash it on a local and pass into `_phase1_5_transients` (add the same kw param). Inside `_phase1_5_transients`, in the `cxn["name"]=="ATTACK"` block, after computing base `dmg`:
```python
from memento.cxn.card import resolve_modifiers
deltas = resolve_modifiers(cxn["predicate"], docs[roles["agent"]], active_construct_ids or [], CONSTRUCTION_REGISTRY)
dmg = max(0, dmg + int(deltas.get("damage", 0)))
computed_hp = arithmetic.clamp_hp(current_hp, dmg)
```
(Keep everything else identical. `CONSTRUCTION_REGISTRY` import is already in the module via definitions; if not, import it.)

- [ ] **Step 5 — Run, expect pass.** `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_modifiers.py tests/unit/test_executor.py tests/unit/test_card_play.py -v`.

- [ ] **Step 6 — Commit.** `feat(cxn): identity + state modifier resolution into attack damage`.

---

## Task 4: `ActivationStore`  [gateway]

In-process per-agent per-turn activation set with TTL, mirroring `npc_registry`.

**Files:** Create `gateway/src/gateway/activation_store.py`; Test `gateway/tests/test_activation_store.py`.

**Interfaces produced:**
```python
def record(agent_id: str, cxn_ids: list[str], ttl_seconds: int = 120) -> None   # REPLACES the set
def active(agent_id: str) -> set[str]                                            # drops expired
def clear(agent_id: str) -> None
```

- [ ] **Step 1 — Failing test.** `gateway/tests/test_activation_store.py`:
```python
import time
from gateway import activation_store as store

def test_record_replaces_and_active_returns_set():
    store.clear("a"); store.record("a", ["mm.attack.v1", "mm.trait.strong.v1"])
    assert store.active("a") == {"mm.attack.v1", "mm.trait.strong.v1"}
    store.record("a", ["mm.move.v1"])                  # replace
    assert store.active("a") == {"mm.move.v1"}

def test_ttl_expiry():
    store.record("b", ["mm.attack.v1"], ttl_seconds=0)
    time.sleep(0.01)
    assert store.active("b") == set()
```

- [ ] **Step 2 — Run, expect fail.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_activation_store.py -v`.

- [ ] **Step 3 — Implement** (mirror `npc_registry` module-dict shape; use a monotonic-free epoch via `time.time()`):
```python
from __future__ import annotations
import time
_store: dict[str, dict[str, float]] = {}      # agent_id -> {construct_id: expiry_epoch}

def record(agent_id: str, cxn_ids: list[str], ttl_seconds: int = 120) -> None:
    exp = time.time() + ttl_seconds
    _store[agent_id] = {cid: exp for cid in cxn_ids}

def active(agent_id: str) -> set[str]:
    now = time.time()
    live = {cid for cid, e in _store.get(agent_id, {}).items() if e > now}
    return live

def clear(agent_id: str) -> None:
    _store.pop(agent_id, None)
```

- [ ] **Step 4 — Run, expect pass.** Same command.
- [ ] **Step 5 — Commit.** `feat(gateway): in-process ActivationStore (per-turn set + TTL)`.

---

## Task 5: `_check_tool_access` activation gate + register `mm_bolt`  [gateway]

The cxn-gated mutation tools require an unlocking construct_id live in the caller's `ActivationStore`; register the new `mm_bolt` structured tool.

**Files:** Modify `gateway/src/gateway/mcp_server.py`, `gateway/src/gateway/cxn_tools.py`; Test `gateway/tests/test_activation_gate.py`.

**Interfaces produced:** `_check_tool_access` raises `RuntimeError("activation_required:...")` for a labeled-but-unactivated cxn-gated tool; `mm_bolt(patient)` registered.

- [ ] **Step 1 — Failing test.** `gateway/tests/test_activation_gate.py` (mirror `test_mcp_server.py` `_jwt_env`/`_with_identity`; patch `check_tool_access` to pass the label gate):
```python
import pytest
from unittest.mock import AsyncMock, patch
from gateway import activation_store as store
from gateway.mcp_server import _check_tool_access, _current_identity

CXN_GATED = "mm_attack"; AGENT = "agent-1"

@pytest.mark.asyncio
async def test_labeled_and_activated_passes():
    store.record(AGENT, ["mm.attack.v1"])
    tok = _current_identity.set(AGENT)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock):
            assert await _check_tool_access(CXN_GATED) == AGENT
    finally: _current_identity.reset(tok)

@pytest.mark.asyncio
async def test_labeled_but_unactivated_raises_activation_required():
    store.clear(AGENT)
    tok = _current_identity.set(AGENT)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock):
            with pytest.raises(RuntimeError) as ei:
                await _check_tool_access(CXN_GATED)
            assert str(ei.value).startswith("activation_required:")
    finally: _current_identity.reset(tok)

@pytest.mark.asyncio
async def test_read_tool_is_exempt():
    store.clear(AGENT)
    tok = _current_identity.set(AGENT)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock):
            assert await _check_tool_access("mm_get_state") == AGENT   # not cxn-gated
    finally: _current_identity.reset(tok)
```

- [ ] **Step 2 — Run, expect fail.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_activation_gate.py -v`.

- [ ] **Step 3 — Gate.** In `mcp_server.py`, build the cxn-gated set + unlock index once at import:
```python
from memento.cxn.definitions import CONSTRUCTION_REGISTRY
from memento.cxn.card import unlock_index
from gateway import activation_store
_UNLOCK_INDEX = unlock_index(CONSTRUCTION_REGISTRY)          # construct_id -> {tools}
_CXN_GATED_TOOLS = {t for tools in _UNLOCK_INDEX.values() for t in tools}   # {mm_move,mm_attack,mm_take,mm_bolt}
```
In `_check_tool_access`, AFTER the existing `check_tool_access` label call succeeds and before `return entity_id`:
```python
if tool_name in _CXN_GATED_TOOLS:
    live = activation_store.active(entity_id)
    unlocked = {t for cid in live for t in _UNLOCK_INDEX.get(cid, set())}
    if tool_name not in unlocked:
        raise RuntimeError(f"activation_required: {tool_name} not unlocked for entity_id={entity_id}")
```

- [ ] **Step 4 — Register `mm_bolt`.** In `cxn_tools.py register_cxn_tools`, add a handler mirroring `mm_attack` for `LIGHTNING_BOLT` (`bolt_cxn = CONSTRUCTION_REGISTRY["LIGHTNING_BOLT"]`):
```python
@mcp.tool(name=bolt_cxn["mcp_tool_name"])
async def mm_bolt(patient: str) -> dict:
    """Hurl a bolt of lightning at a target (patient UUID); consumes a spark reagent."""
    agent_id = await _check_tool_access(bolt_cxn["mcp_tool_name"])
    return await _run(bolt_cxn, agent_id, {"agent": agent_id, "patient": patient},
                      summary=f"bolted {patient[:8]}...")
```
(`_run` already wraps `executor.execute`; Task 8 adds the `active_construct_ids` arg to `_run`.)

- [ ] **Step 5 — Run, expect pass.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_activation_gate.py tests/test_mcp_server.py -v`.
- [ ] **Step 6 — Commit.** `feat(gateway): cxn-activation gate in _check_tool_access + mm_bolt tool`.

---

## Task 6: Activation push endpoint + `require_jwt`  [gateway]

`POST /v1/agents/{agent_id}/activation` records the per-turn set; a `require_jwt` dependency gates it (the outer app has no Bearer middleware).

**Files:** Create `gateway/src/gateway/deps.py`, `gateway/src/gateway/routes/activation.py`; Modify `gateway/src/gateway/app.py`; Test `gateway/tests/test_activation_route.py`.

**Interfaces produced:** `require_jwt` dep returns claims; route returns `{"unlocked": [tool_names]}`; `403 identity_mismatch` when `sub != agent_id`.

- [ ] **Step 1 — Failing test** (httpx ASGITransport against the FastAPI `app`; mint JWT via `sign_jwt`):
```python
import pytest, httpx
from gateway.engine_auth import sign_jwt

@pytest.fixture(autouse=True)
def _jwt_env(monkeypatch): monkeypatch.setenv("JWT_SECRET", "unit-test-secret")

@pytest.mark.asyncio
async def test_activation_records_and_returns_unlocked():
    from gateway.app import app
    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/agents/agent-7/activation",
                         json={"cxn_ids": ["mm.attack.v1", "mm.trait.strong.v1"]},
                         headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200
    assert set(r.json()["unlocked"]) == {"mm_attack"}        # strong unlocks nothing
    from gateway import activation_store
    assert "mm.attack.v1" in activation_store.active("agent-7")

@pytest.mark.asyncio
async def test_sub_mismatch_403():
    from gateway.app import app
    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/agents/OTHER/activation", json={"cxn_ids": []},
                         headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403 and r.json()["detail"]["error"] == "identity_mismatch"
```

- [ ] **Step 2 — Run, expect fail.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_activation_route.py -v` (404 — route not mounted).

- [ ] **Step 3 — `deps.py`.**
```python
from fastapi import Header, HTTPException
from gateway.engine_auth import identity_from_authorization

async def require_jwt(authorization: str = Header("", alias="Authorization")) -> dict:
    claims = identity_from_authorization(authorization)
    if not claims:
        raise HTTPException(status_code=401, detail={"error": "unauthorized"},
                            headers={"WWW-Authenticate": 'Bearer realm="memento-engine"'})
    return claims
```

- [ ] **Step 4 — `routes/activation.py`.**
```python
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from gateway.deps import require_jwt
from gateway import activation_store
from gateway.mcp_server import _UNLOCK_INDEX

router = APIRouter()

class ActivationBody(BaseModel):
    cxn_ids: list[str]
    ttl_seconds: int | None = None

@router.post("/v1/agents/{agent_id}/activation")
async def activate(agent_id: str, body: ActivationBody, claims: dict = Depends(require_jwt)):
    if claims["sub"] != agent_id:
        raise HTTPException(status_code=403, detail={"error": "identity_mismatch"})
    activation_store.record(agent_id, body.cxn_ids, body.ttl_seconds or 120)
    unlocked = sorted({t for cid in body.cxn_ids for t in _UNLOCK_INDEX.get(cid, set())})
    return {"unlocked": unlocked}
```

- [ ] **Step 5 — Wire in `app.py`.** `from gateway.routes import activation` and `app.include_router(activation.router)` (no `/api` prefix — the route already carries `/v1/...`). Place it before the StaticFiles catch-all mount.

- [ ] **Step 6 — Run, expect pass.** Same command.
- [ ] **Step 7 — Commit.** `feat(gateway): /v1/agents/{id}/activation push endpoint + require_jwt dep`.

---

## Task 7: REST facade `POST /v1/tools/{tool}`  [gateway]

Second transport over the existing handlers, same JWT identity + `_check_tool_access` gating.

**Files:** Create `gateway/src/gateway/routes/tools.py`; Modify `gateway/src/gateway/app.py`, `gateway/src/gateway/mcp_server.py` (set `_current_identity` from the REST claims so the shared gate works); Test `gateway/tests/test_tools_facade.py`.

**Interfaces produced:** `POST /v1/tools/{tool_name}` JSON body = tool args; returns the tool's dict; `403` with the stable marker on gating failure; `404` unknown tool.

- [ ] **Step 1 — Failing test** (REST↔MCP parity on a read tool that needs no activation; and a gated 403). Use a read tool to keep the facade test independent of executor state:
```python
import pytest, httpx
from unittest.mock import AsyncMock, patch
from gateway.engine_auth import sign_jwt

@pytest.fixture(autouse=True)
def _jwt_env(monkeypatch): monkeypatch.setenv("JWT_SECRET", "unit-test-secret")

@pytest.mark.asyncio
async def test_rest_facade_calls_gated_handler():
    from gateway.app import app
    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock), \
         patch("gateway.routes.tools._dispatch_tool", new_callable=AsyncMock, return_value={"ok": True}) as disp:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/tools/mm_get_state", json={"entity_name": "x"},
                             headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    disp.assert_awaited_once()

@pytest.mark.asyncio
async def test_rest_facade_unknown_tool_404():
    from gateway.app import app
    tok = sign_jwt("agent-7", type="npc", ttl_seconds=3600)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/tools/not_a_tool", json={}, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 404
```

- [ ] **Step 2 — Run, expect fail.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_tools_facade.py -v`.

- [ ] **Step 3 — `routes/tools.py`.** The route sets `_current_identity` from the JWT `sub` (so the shared `_check_tool_access` gate works identically to `/mcp`), then dispatches to the MCP tool implementation by name and maps marker strings to HTTP codes:
```python
from fastapi import APIRouter, Depends, HTTPException, Request
from gateway.deps import require_jwt
from gateway.mcp_server import _current_identity

router = APIRouter()

async def _dispatch_tool(tool_name: str, args: dict) -> dict:
    """Invoke the registered MCP tool implementation by name (shared handler core)."""
    from gateway.mcp_server import get_tool_callable      # add this helper in mcp_server (Step 4)
    fn = get_tool_callable(tool_name)
    if fn is None:
        raise KeyError(tool_name)
    return await fn(**args)

@router.post("/v1/tools/{tool_name}")
async def call_tool(tool_name: str, request: Request, claims: dict = Depends(require_jwt)):
    args = await request.json() if await request.body() else {}
    tok = _current_identity.set(claims["sub"])
    try:
        return await _dispatch_tool(tool_name, args)
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "unknown_tool", "tool": tool_name})
    except RuntimeError as exc:
        msg = str(exc)
        marker = msg.split(":", 1)[0]
        code = 401 if marker == "identity_missing" else 403
        raise HTTPException(status_code=code, detail={"error": marker, "message": msg})
    finally:
        _current_identity.reset(tok)
```

- [ ] **Step 4 — Shared handler core in `mcp_server.py`.** Add a registry of tool name → async callable populated alongside the `@mcp.tool` registration (the FastMCP wrapper already holds the callable on `.fn`/`.func`; expose it):
```python
_TOOL_CALLABLES: dict[str, "Callable[..., Awaitable[dict]]"] = {}
def get_tool_callable(name: str):
    return _TOOL_CALLABLES.get(name)
```
In `build_mcp_app`, after each `_register_*`/`register_cxn_tools` call, populate `_TOOL_CALLABLES` from the FastMCP tool manager (iterate `mcp._tool_manager._tools` and store `tool.fn`), OR have each registration helper also register its callable. Keep MCP and REST calling the SAME callable — no logic duplicated.

- [ ] **Step 5 — Wire in `app.py`.** `from gateway.routes import tools` + `app.include_router(tools.router)` (before StaticFiles). Ensure `build_mcp_app` runs (populating `_TOOL_CALLABLES`) during lifespan before the first REST call — it does (mounted in `lifespan`).

- [ ] **Step 6 — Run, expect pass.** Same command + `tests/test_mcp_server.py` (parity intact).
- [ ] **Step 7 — Commit.** `feat(gateway): POST /v1/tools/{tool} REST facade over shared handler cores`.

---

## Task 8: Play-path wiring + end-to-end  [engine + gateway]

Structured handlers and `mm_act` source `active_construct_ids` from the `ActivationStore` and pass them into `execute`; prove the full loop.

**Files:** Modify `gateway/src/gateway/cxn_tools.py`, `engine/src/memento/cxn/turn_router.py`; Test `gateway/tests/test_card_loop_e2e.py`.

**Interfaces produced:** `_run(..., active_construct_ids=...)`; `TurnRouter.handle(text, actor_id, *, active_construct_ids=None)`.

- [ ] **Step 1 — Failing e2e test** (activate → structured `mm_attack` applies STRONG; without activation → `activation_required`). Build a `FastMCP` with `register_cxn_tools` over a seeded `InMemoryStateRepository`, patch `check_tool_access` (label gate) but NOT the activation gate:
```python
import pytest, json
from unittest.mock import AsyncMock, patch
from mcp.server.fastmcp import FastMCP
from gateway.cxn_tools import register_cxn_tools
from gateway import activation_store
from gateway.mcp_server import _current_identity
# import engine fixtures KAEL, GOBLIN, IRON_SWORD + builders

@pytest.mark.asyncio
async def test_activate_then_attack_applies_strong():
    repo = _world_goblin_hp(20)
    mcp = FastMCP("t"); register_cxn_tools(mcp, None, repo, NoopChainMirror(), CapturingMemoryClient())
    activation_store.record(KAEL, ["mm.attack.v1", "mm.trait.strong.v1"])
    tok = _current_identity.set(KAEL)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock), \
             patch("gateway.cxn_tools.broadcast_tool_event", new_callable=AsyncMock):
            res = await mcp.call_tool("mm_attack", {"patient": GOBLIN, "instrument": IRON_SWORD})
    finally: _current_identity.reset(tok)
    goblin = await repo.get_entity(GOBLIN)
    assert goblin["attrs"]["hp"] == 9          # 20 - (9+2 STRONG)

@pytest.mark.asyncio
async def test_attack_without_activation_blocked():
    repo = _world_goblin_hp(20)
    mcp = FastMCP("t"); register_cxn_tools(mcp, None, repo, NoopChainMirror(), CapturingMemoryClient())
    activation_store.clear(KAEL)
    tok = _current_identity.set(KAEL)
    try:
        with patch("gateway.mcp_server.check_tool_access", new_callable=AsyncMock), \
             patch("gateway.cxn_tools.broadcast_tool_event", new_callable=AsyncMock):
            with pytest.raises(Exception) as ei:       # FastMCP surfaces the RuntimeError
                await mcp.call_tool("mm_attack", {"patient": GOBLIN, "instrument": IRON_SWORD})
            assert "activation_required" in str(ei.value)
    finally: _current_identity.reset(tok)
```

- [ ] **Step 2 — Run, expect fail.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_card_loop_e2e.py -v` (STRONG not applied — `_run` passes no active ids).

- [ ] **Step 3 — Thread active ids in `cxn_tools._run`.** Add `from gateway import activation_store`. Change `_run` to read the caller's set and pass it:
```python
async def _run(cxn, agent_id, bound_roles, summary):
    active = list(activation_store.active(agent_id))
    matched = MatchedCxn(cxn=cxn, bound_roles=bound_roles)
    try:
        update = await executor.execute(matched["cxn"], caller_id=agent_id,
                                        bindings=matched["bound_roles"], active_construct_ids=active)
    except ConstructionError as exc:
        return {"status": "rejected", "cause": str(exc)}
    ...
```
Do the same in the `mm_act` path: in `register_mm_act`, pass `active_construct_ids=list(activation_store.active(actor_id))` into `router.handle(...)`.

- [ ] **Step 4 — Thread through `TurnRouter`.** In `turn_router.py`, add `*, active_construct_ids=None` to `handle(...)` and forward it to `executor.execute(..., active_construct_ids=active_construct_ids)`. (Additive; existing callers/tests unaffected.)

- [ ] **Step 5 — Run, expect pass.** `cd gateway && PYTHONPATH=src python -m pytest tests/test_card_loop_e2e.py -v` and `cd engine && PYTHONPATH=src python -m pytest tests/unit/test_turn_router.py -v`.
- [ ] **Step 6 — Commit.** `feat: wire per-turn activation set into card play (structured + mm_act)`.

---

## Verification

- **Engine:** `cd engine && PYTHONPATH=src python -m pytest tests/unit tests/integration -v` — all green, including the pre-existing `test_executor.py`/`test_vertical_slice.py` (additive discipline proof) and the new `test_card_schema/test_card_play/test_modifiers`.
- **Gateway:** `cd gateway && PYTHONPATH=src python -m pytest tests/ -v` — all green, including the new activation-store/gate/route/facade/e2e tests and the pre-existing `test_mcp_server.py`.
- **End-to-end loop (manual, optional):** with `JWT_SECRET` set, boot the gateway; `POST /v1/agents/{npc}/activation {"cxn_ids":["mm.attack.v1","mm.trait.strong.v1"]}` (NPC JWT) → `{"unlocked":["mm_attack"]}`; then `POST /v1/tools/mm_attack {"patient":<uuid>,"instrument":<uuid>}` (same JWT) → HP drops by base+2; the same call with no prior activation → `403 activation_required`. Lightning Bolt: with a `spark_reagent` in inventory → deals 3 + consumes it; without → `cost_unpayable`.
- **Self-check:** no existing `StatePrimitive` op branch, ATTACK damage path, or `execute()` positional signature changed; the 6-card registry imports clean (`_validate_conditions` passes); markers `activation_required:`/`cost_unpayable:`/`identity_mismatch` present on both transports.

## PR plan

Single PR `cxn/card-model` → `agent-runtime/integration-docs` (or `canon`/the mmori base the user prefers). Engine + gateway changes ship together (the gateway gate imports the engine card helpers). The kernel identity-DAG that auto-populates the activation set is a separate, later integration (forward map §12) — this slice injects construct_ids via the activation endpoint/store.

## Execution

On approval, materialise as `memento-mori/docs/superpowers/plans/2026-06-20-mmori-construction-card-model.md`, then execute via subagent-driven-development — Tasks 1→2→3 (engine, sequential: 2 and 3 both touch the executor) then 4→5→6→7→8 (gateway; 4 before 5/6/7; 8 last as the integration). Engine and gateway tasks can interleave once Task 1 lands (the gateway gate in Task 5 imports `unlock_index`/`CONSTRUCTION_REGISTRY` from Task 1).
