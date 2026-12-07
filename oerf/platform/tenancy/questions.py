"""``QUESTION#{policy}`` rows. A missing row keeps the packaged keyword map."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from oerf.platform.tenancy.published import PublishedRows

Reply = tuple[str, bool, dict[str, str]]
Outcome = tuple[str, bool, tuple[tuple[str, str], ...]]


@dataclass(frozen=True)
class ResolvedQuestion:
    """Published question settings for one policy, merged over packaged defaults."""

    keywords: dict[str, Reply]
    fault_code_pattern: str | None = None
    prompt: str = ""


def resolve_question(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
    *,
    version: int | None = None,
) -> ResolvedQuestion:
    """Load the policy's question row once and derive keywords, pattern, and prompt."""

    named = policy_id.strip() if isinstance(policy_id, str) else ""
    row = _row(tenant_id, named, store, version=version)
    return ResolvedQuestion(
        keywords=_keywords_from_row(named, row),
        fault_code_pattern=_pattern_from_row(row),
        prompt=_prompt_from_row(row),
    )


def keyword_map(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
    *,
    version: int | None = None,
) -> dict[str, Reply]:
    """Packaged keywords for this policy, with a published row overlaid."""

    named = policy_id.strip() if isinstance(policy_id, str) else ""
    row = _row(tenant_id, named, store, version=version)
    return _keywords_from_row(named, row)


def fault_code_pattern(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
    *,
    version: int | None = None,
) -> str | None:
    """A published fault-code pattern, or ``None`` to keep the packaged one."""

    named = policy_id.strip() if isinstance(policy_id, str) else ""
    row = _row(tenant_id, named, store, version=version)
    return _pattern_from_row(row)


def question_prompt(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
    *,
    version: int | None = None,
) -> str:
    named = policy_id.strip() if isinstance(policy_id, str) else ""
    row = _row(tenant_id, named, store, version=version)
    return _prompt_from_row(row)


def _keywords_from_row(policy_id: str, row: Mapping[str, Any] | None) -> dict[str, Reply]:
    from oerf.platform.cadence.interpret import _REPLIES, _REPLIES_BY_POLICY

    base = dict(_REPLIES_BY_POLICY.get(policy_id, _REPLIES))
    if row is None:
        return base
    allowed = _allowed_outcomes(base)
    for source_name in ("keywords", "facility_answers"):
        raw = row.get(source_name)
        if not isinstance(raw, dict):
            continue
        for word, spec in raw.items():
            parsed = _reply(word, spec, allowed=allowed)
            if parsed is not None:
                folded, answer = parsed
                base[folded] = answer
    return base


def _pattern_from_row(row: Mapping[str, Any] | None) -> str | None:
    if row is None:
        return None
    pattern = row.get("fault_code_pattern")
    if isinstance(pattern, str) and pattern.strip():
        return pattern.strip()
    return None


def _prompt_from_row(row: Mapping[str, Any] | None) -> str:
    prompt = row.get("prompt") if isinstance(row, Mapping) else None
    return prompt.strip() if isinstance(prompt, str) and prompt.strip() else ""


def _row(
    tenant_id: str | None,
    policy_id: str,
    store: PublishedRows | None,
    *,
    version: int | None = None,
) -> Mapping[str, Any] | None:
    if store is None or not tenant_id or not policy_id:
        return None
    if version is not None and version <= 0:
        return None
    try:
        if version is None:
            row = store.questions(tenant_id, policy_id)
        else:
            row = store.questions(tenant_id, policy_id, version=version)
    except Exception:
        return None
    return row if isinstance(row, Mapping) else None


def _allowed_outcomes(base: Mapping[str, Reply]) -> frozenset[Outcome]:
    return frozenset(
        (intent, valid, tuple(sorted(fields.items()))) for intent, valid, fields in base.values()
    )


def _reply(
    word: object,
    spec: object,
    *,
    allowed: frozenset[Outcome],
) -> tuple[str, Reply] | None:
    if not isinstance(word, str) or not isinstance(spec, Mapping):
        return None
    folded = " ".join(word.strip().casefold().replace("_", " ").split())
    intent = spec.get("intent")
    valid = spec.get("valid")
    fields = spec.get("fields", {})
    if not folded or not isinstance(intent, str) or not isinstance(valid, bool):
        return None
    if not isinstance(fields, dict):
        return None
    if any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in fields.items()
    ):
        return None
    outcome: Outcome = (intent, valid, tuple(sorted(fields.items())))
    if outcome not in allowed:
        return None
    return folded, (intent, valid, dict(fields))
