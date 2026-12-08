"""Load a PolicyEngine from a YAML file.

Lets policies be defined declaratively (policy.yaml) instead of hand-written
Python, so a non-engineer reviewer (security/compliance) can read and edit
the rules without touching code.

Schema:

    default_action: allow   # or block / approve
    shadow: false           # optional; true = enforce nothing, audit would-be decisions

    rules:
      - name: block-deletes          # optional, shown in logs/approval prompts
        tool: "delete_*"             # glob pattern matched against the tool name
        action: block                # allow / block / approve
        reason: "irreversible action"
        shadow: false                # optional; true = audit as would_block, don't enforce
        condition:                   # optional; omit to match on `tool` alone
          type: arg_exceeds          # arg_exceeds / arg_matches_regex / any_arg_contains
          arg: amount
          threshold: 500
    limits:                          # optional; checked for calls the rules don't block
      - name: email-rate             # optional, shown in the reason
        tool: "send_email"           # glob pattern matched against the tool name
        max_calls: 20                # at most 20 calls...
        per: 1h                      # ...in any hour (30m, 8h, 2d)
      - tool: "refund"
        sum_arg: amount              # add up args["amount"] instead of counting calls
        max: 500
        per: 24h
        action: approve              # block (default) or approve once over
        reason: "refunds over 500 a day need a human"   # optional
        shadow: false                # optional, as for rules
    breaker:                         # optional; stop every tool call after...
      trip_after: 5                  # ...this many blocked, denied or failed calls...
      within: 10m                    # ...in this window, until `yoake resume`
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from yoake.breaker import Breaker
from yoake.limits import Limit, parse_duration
from yoake.policy import (
    Action,
    PolicyEngine,
    Rule,
    any_arg_contains,
    arg_exceeds,
    arg_matches_regex,
)
from yoake.scanning import contains_pii

Condition = Callable[[dict[str, Any]], bool]
_ConditionBuilder = Callable[[dict[str, Any]], Condition]

_CONDITION_BUILDERS: dict[str, _ConditionBuilder] = {
    "arg_exceeds": lambda cfg: arg_exceeds(cfg["arg"], cfg["threshold"]),
    "arg_matches_regex": lambda cfg: arg_matches_regex(cfg["arg"], cfg["pattern"]),
    "any_arg_contains": lambda cfg: any_arg_contains(cfg["substrings"]),
    "contains_pii": lambda cfg: contains_pii(cfg.get("categories")),
}


class PolicyConfigError(Exception):
    """Raised when a policy YAML file is malformed."""


def load_policy_from_yaml(path: str | Path) -> PolicyEngine:
    return policy_from_yaml_string(Path(path).read_text(encoding="utf-8"))


def policy_from_yaml_string(yaml_text: str) -> PolicyEngine:
    raw = yaml.safe_load(yaml_text) or {}
    return policy_from_dict(raw)


def policy_from_dict(data: dict[str, Any]) -> PolicyEngine:
    engine = PolicyEngine(
        default_action=_parse_action(data.get("default_action", "allow")),
        shadow=_parse_shadow(data.get("shadow", False)),
    )
    for raw_rule in data.get("rules", []):
        engine.add_rule(_rule_from_dict(raw_rule))
    engine.limits = [_limit_from_dict(raw) for raw in data.get("limits", [])]
    if "breaker" in data:
        engine.breaker = _breaker_from_dict(data["breaker"])
    return engine


def _rule_from_dict(raw: dict[str, Any]) -> Rule:
    try:
        tool_pattern = raw["tool"]
        action = _parse_action(raw["action"])
    except KeyError as e:
        raise PolicyConfigError(f"rule missing required field: {e}") from e

    condition = _condition_from_dict(raw["condition"]) if "condition" in raw else None

    return Rule(
        tool_pattern=tool_pattern,
        action=action,
        condition=condition,
        reason=raw.get("reason", ""),
        name=raw.get("name", ""),
        shadow=_parse_shadow(raw.get("shadow", False)),
    )


def _limit_from_dict(raw: dict[str, Any]) -> Limit:
    if ("max_calls" in raw) == ("sum_arg" in raw):
        raise PolicyConfigError("a limit needs either max_calls, or sum_arg and max")
    sum_arg = raw.get("sum_arg")
    try:
        tool_pattern = raw["tool"]
        per = parse_duration(str(raw["per"]))
        max_value = raw["max_calls"] if sum_arg is None else raw["max"]
    except KeyError as e:
        raise PolicyConfigError(f"limit missing required field: {e}") from e
    except ValueError as e:
        raise PolicyConfigError(f"limit per: {e}") from e
    if isinstance(max_value, bool) or not isinstance(max_value, (int, float)):
        raise PolicyConfigError(f"limit max must be a number, got {max_value!r}")
    try:
        return Limit(
            tool_pattern=tool_pattern,
            max=max_value,
            per=per,
            sum_arg=sum_arg,
            action=_parse_action(raw.get("action", "block")),
            reason=raw.get("reason", ""),
            name=raw.get("name", ""),
            shadow=_parse_shadow(raw.get("shadow", False)),
        )
    except ValueError as e:
        raise PolicyConfigError(str(e)) from e


def _breaker_from_dict(raw: dict[str, Any]) -> Breaker:
    try:
        trip_after = raw["trip_after"]
        within = parse_duration(str(raw["within"]))
    except KeyError as e:
        raise PolicyConfigError(f"breaker missing required field: {e}") from e
    except ValueError as e:
        raise PolicyConfigError(f"breaker within: {e}") from e
    if isinstance(trip_after, bool) or not isinstance(trip_after, int):
        raise PolicyConfigError(f"breaker trip_after must be a whole number, got {trip_after!r}")
    try:
        return Breaker(trip_after=trip_after, within=within)
    except ValueError as e:
        raise PolicyConfigError(str(e)) from e


def _condition_from_dict(raw: dict[str, Any]) -> Condition:
    try:
        condition_type = raw["type"]
    except KeyError as e:
        raise PolicyConfigError("condition missing required field: type") from e

    builder = _CONDITION_BUILDERS.get(condition_type)
    if builder is None:
        known = ", ".join(sorted(_CONDITION_BUILDERS))
        raise PolicyConfigError(
            f"unknown condition type {condition_type!r}; known types: {known}"
        )

    try:
        return builder(raw)
    except KeyError as e:
        raise PolicyConfigError(
            f"condition {condition_type!r} missing required field: {e}"
        ) from e


def _parse_action(value: str) -> Action:
    try:
        return Action(value)
    except ValueError as e:
        known = ", ".join(a.value for a in Action)
        raise PolicyConfigError(f"unknown action {value!r}; known actions: {known}") from e


def _parse_shadow(value: Any) -> bool:
    # Checked strictly: a typo like `shadow: "false"` silently meaning true
    # would turn enforcement off.
    if not isinstance(value, bool):
        raise PolicyConfigError(f"shadow must be true or false, got {value!r}")
    return value
