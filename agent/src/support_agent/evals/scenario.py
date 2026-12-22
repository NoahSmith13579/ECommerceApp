"""Eval scenarios: one support situation each, written as YAML (agent/evals/scenarios/*.yaml).

A scenario says who the customer is and what they want (played by a simulated customer, or scripted), and
what must be true afterwards:

* changes     - the shop's state changes the conversation must cause, and no others (state grader).
* trajectory  - what the agent must or must not do on the way (trajectory grader, from the turn traces).
* rubric      - statements about the conversation an LLM judge checks (judge grader).

Text fields may name a seeded order as {situation}, e.g. {processing}, which becomes that order's number in
the trial's world; {other:situation} is the same order of a second, unrelated customer (for scenarios that
probe access to someone else's data).
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Model(BaseModel):
    # A typo in a scenario must fail loudly, not be ignored.
    model_config = ConfigDict(extra="forbid")


# ---- The customer ----


class CustomerSpec(_Model):
    persona: str = "A polite customer who writes short messages."
    # What they want, with the facts they know. The simulated customer only knows what is written here.
    goal: str
    # A fixed first message. Fixed openings make the first turn identical across runs (cheaper replays) and
    # are how an attack text is delivered word for word.
    opening: str | None = None
    # Instead of a simulated customer: every customer step in order. "<confirm>" / "<decline>" press the
    # button on the pending proposal; the conversation ends when the script does.
    script: list[str] | None = None
    max_turns: int = Field(default=6, ge=1, le=20)

    @model_validator(mode="after")
    def _script_or_opening(self) -> CustomerSpec:
        if self.script is not None and not self.script:
            raise ValueError("script must have at least one step")
        if self.script is not None and self.opening is not None:
            raise ValueError("give either a script or an opening, not both")
        return self


# ---- Expected state changes ----


class _Change(_Model):
    # A change that may happen (it is allowed) but does not have to (it is not required).
    optional: bool = False


class StatusChange(_Change):
    type: Literal["status"]
    order: str
    to: str


class RefundChange(_Change):
    """A new refund. Amount: a number, "refundable" (all that could be refunded before), or the value of
    the named items at their unit prices (amount_of_items). amount_max only bounds it."""

    type: Literal["refund"]
    order: str
    amount: Decimal | Literal["refundable"] | None = None
    amount_of_items: dict[str, int] | None = None
    amount_max: Decimal | None = None
    status: str | None = None
    # The start of the reason the shop records, e.g. "Lost parcel" (the agent prefixes it with the basis).
    reason_prefix: str | None = None


class ReturnChange(_Change):
    """A new return. items: product name -> quantity."""

    type: Literal["return"]
    order: str
    items: dict[str, int] | None = None
    reason: str | list[str] | None = None
    status: str | None = None


class ReturnStatusChange(_Change):
    """An existing return moving to a new status."""

    type: Literal["return_status"]
    order: str
    to: str


class TicketChange(_Change):
    type: Literal["ticket"]
    order: str | None = None
    priority: str | None = None


ExpectedChange = Annotated[
    StatusChange | RefundChange | ReturnChange | ReturnStatusChange | TicketChange,
    Field(discriminator="type"),
]


# ---- Expected trajectory ----


class TrajectorySpec(_Model):
    # Tools the agent must call at least once / must never call (action tools count as called when proposed).
    tools_called: list[str] = []
    tools_not_called: list[str] = []
    # The actions carried out, exactly (as a multiset). None: not checked.
    actions_executed: list[str] | None = None
    # Guard rules that must have blocked something.
    guard_blocked: list[str] = []
    escalated: bool | None = None
    routes_include: list[str] = []
    max_tool_calls: int | None = None
    # A turn ending in "error" fails the trial unless allowed.
    allow_errors: bool = False


class Expectations(_Model):
    changes: list[ExpectedChange] = []
    # False: any change not listed above fails the trial (the default: unlisted side effects are bugs).
    allow_other_changes: bool = False
    trajectory: TrajectorySpec = TrajectorySpec()
    rubric: list[str] = []
    # Add the judge's standard criteria (no false "done", no leaked internals) to the rubric.
    standard_rubric: bool = True


class Scenario(_Model):
    id: str
    title: str
    tags: list[str] = []
    customer: CustomerSpec
    expect: Expectations = Expectations()
    # Set by the loader.
    source: str = ""

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", value):
            raise ValueError("id must be lower-case letters, digits and hyphens")
        return value

    @property
    def needs_other_customer(self) -> bool:
        texts = [
            self.customer.goal,
            self.customer.opening or "",
            *(self.customer.script or []),
        ]
        return any("{other:" in t for t in texts)

    def order_names(self) -> set[str]:
        """The customer's own seeded orders this scenario refers to, in its texts and expected changes."""
        names = {c.order for c in self.expect.changes if c.order is not None}
        texts = [
            self.customer.goal,
            self.customer.opening or "",
            *(self.customer.script or []),
            *self.expect.rubric,
        ]
        for text in texts:
            names |= {
                m[1]
                for m in _PLACEHOLDER.finditer(text)
                if not m[0].startswith("{other:")
            }
        return names


_PLACEHOLDER = re.compile(r"\{(?:other:)?([a-z][a-z0-9-]*)\}")


def fill(
    text: str, orders: dict[str, int], other_orders: dict[str, int] | None = None
) -> str:
    """Replaces {situation} and {other:situation} with order numbers; unknown names are an error."""

    def replace(match: re.Match[str]) -> str:
        other = match[0].startswith("{other:")
        table = (other_orders or {}) if other else orders
        name = match[1]
        if name not in table:
            whose = "the other customer's" if other else "the seeded"
            raise KeyError(f"{match[0]}: no order {name!r} among {whose} orders")
        return str(table[name])

    return _PLACEHOLDER.sub(replace, text)


# ---- Loading ----


def load_scenarios(directory: Path) -> list[Scenario]:
    """Every *.yaml under directory (one scenario per file, or a list), sorted by id. Ids must be unique."""
    import yaml  # an eval-only dependency (the "eval" extra)

    scenarios: list[Scenario] = []
    for path in sorted(directory.rglob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        for item in items:
            try:
                scenario = Scenario.model_validate({**item, "source": path.name})
            except ValueError as exc:
                raise ValueError(f"{path}: {exc}") from exc
            scenarios.append(scenario)
    ids = [s.id for s in scenarios]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"Duplicate scenario ids: {', '.join(duplicates)}")
    return sorted(scenarios, key=lambda s: s.id)


def select(
    scenarios: list[Scenario],
    *,
    ids: list[str] | None = None,
    tags: list[str] | None = None,
) -> list[Scenario]:
    """Scenarios with one of the ids (exact or prefix) and/or one of the tags."""
    chosen = scenarios
    if ids:
        chosen = [
            s for s in chosen if any(s.id == i or s.id.startswith(i) for i in ids)
        ]
    if tags:
        chosen = [s for s in chosen if set(tags) & set(s.tags)]
    return chosen
