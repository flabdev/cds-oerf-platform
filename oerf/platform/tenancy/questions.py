"""``QUESTION#{policy}`` rows. A missing row keeps the packaged keyword map."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oerf.platform.tenancy.published import PublishedRows

Reply = tuple[str, bool, dict[str, str]]


def keyword_map(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
) -> dict[str, Reply]:
    """Packaged keywords for this policy, with a published row overlaid."""

    from oerf.platform.cadence.interpret import _REPLIES, _REPLIES_BY_POLICY

    named = policy_id.strip() if isinstance(policy_id, str) else ""
    base = dict(_REPLIES_BY_POLICY.get(named, _REPLIES))
    row = _row(tenant_id, named, store)
    if row is None:
        return base
    for source_name in ("keywords", "facility_answers"):
        raw = row.get(source_name)
        if not isinstance(raw, dict):
            continue
        for word, spec in raw.items():
            parsed = _reply(word, spec)
            if parsed is not None:
                folded, answer = parsed
                base[folded] = answer
    return base


def fault_code_pattern(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
) -> str | None:
    """A published fault-code pattern, or ``None`` to keep the packaged one."""

    named = policy_id.strip() if isinstance(policy_id, str) else ""
    row = _row(tenant_id, named, store)
    if row is None:
        return None
    pattern = row.get("fault_code_pattern")
    if isinstance(pattern, str) and pattern.strip():
        return pattern.strip()
    return None


def question_prompt(
    tenant_id: str | None,
    policy_id: str | None,
    store: PublishedRows | None = None,
) -> str:
    named = policy_id.strip() if isinstance(policy_id, str) else ""
    row = _row(tenant_id, named, store)
    prompt = row.get("prompt") if isinstance(row, Mapping) else None
    return prompt if isinstance(prompt, str) else ""


def _row(
    tenant_id: str | None,
    policy_id: str,
    store: PublishedRows | None,
) -> Mapping[str, Any] | None:
    if store is None or not tenant_id or not policy_id:
        return None
    try:
        row = store.questions(tenant_id, policy_id)
    except Exception:
        return None
    return row if isinstance(row, Mapping) else None


def _reply(word: object, spec: object) -> tuple[str, Reply] | None:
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
    cleaned = {str(key): str(value) for key, value in fields.items()}
    return folded, (intent, valid, cleaned)
