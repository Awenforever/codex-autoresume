"""Best-effort human-readable labels for quota account ids (local only)."""

from __future__ import annotations

import base64
import json
import os
import re


def default_cc_switch_auth() -> str:
    return os.path.join(os.path.expanduser("~"), ".cc-switch",
                        "codex_oauth_auth.json")


def _clean(value: str | None) -> str:
    return " ".join(str(value or "").split())[:60]


def _base_label(email: str | None, workspace: str | None) -> str | None:
    parts = [p for p in (_clean(workspace), _clean(email)) if p]
    return " · ".join(parts) if parts else None


def _cc_switch_catalog(path: str | None = None) -> dict[str, str]:
    """chatgpt_account_id -> 'workspace · email' from CC Switch metadata.

    Only metadata fields are read; token fields are never returned or logged.
    """
    p = path or default_cc_switch_auth()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    out: dict[str, str] = {}
    accounts = data.get("accounts") if isinstance(data, dict) else None
    if isinstance(accounts, dict):
        for item in accounts.values():
            if not isinstance(item, dict):
                continue
            acc = str(item.get("chatgpt_account_id") or "").strip().lower()
            base = _base_label(item.get("email"), item.get("workspace_name"))
            if acc and base:
                out[acc] = base
    return out


def _id_token_catalog(auth_path: str) -> dict[str, str]:
    """Fallback label from auth.json id_token claims when the account matches."""
    try:
        with open(auth_path, encoding="utf-8") as f:
            auth = json.load(f)
        tok = (auth.get("tokens") or {}).get("id_token") or ""
        payload = tok.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode()))
        authc = claims.get("https://api.openai.com/auth") or {}
        acc = str(authc.get("chatgpt_account_id") or "").strip().lower()
        base = _base_label(claims.get("email"), None)
        if acc and base:
            return {acc: base}
    except Exception:
        pass
    return {}


def load_catalog(auth_path: str, cc_switch_path: str | None = None
                 ) -> dict[str, str]:
    cat = _cc_switch_catalog(cc_switch_path)
    if auth_path:
        for k, v in _id_token_catalog(auth_path).items():
            cat.setdefault(k, v)
    return cat


def format_label(base: str | None, plan: str | None = None) -> str | None:
    if not base:
        return None
    plan = _clean(plan)
    return "%s（%s）" % (base, plan) if plan else base


def resolve_label(account_id: str | None, auth_path: str,
                  plan: str | None = None,
                  cc_switch_path: str | None = None) -> str | None:
    if not account_id:
        return None
    cat = load_catalog(auth_path, cc_switch_path)
    return format_label(cat.get(account_id.strip().lower()), plan)


_PREFIX_RE = re.compile(r"\b([0-9a-fA-F]{6})…")


def enrich_event_log(events: list[dict], catalog: dict[str, str]) -> int:
    """Rewrite historical account_switch rows' 6-hex prefixes to labels."""
    by_prefix: dict[str, str] = {}
    conflicts: set[str] = set()
    for acc, label in catalog.items():
        p = acc[:6].lower()
        if p in by_prefix and by_prefix[p] != label:
            conflicts.add(p)
        else:
            by_prefix[p] = label
    for p in conflicts:
        by_prefix.pop(p, None)
    changed = 0
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "account_switch":
            continue
        hit = False
        for key in ("zh", "en"):
            text = e.get(key)
            if not isinstance(text, str):
                continue

            def repl(m):
                nonlocal hit
                label = by_prefix.get(m.group(1).lower())
                if not label:
                    return m.group(0)
                hit = True
                return label

            new = _PREFIX_RE.sub(repl, text)
            if new != text:
                e[key] = new
        if hit:
            changed += 1
    return changed
