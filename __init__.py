"""Declarative delegation router for Hermes Agent.

Combines two native Hermes seams with zero hardcoded agent names or skill lists:
1. ``DelegationProvider`` (``delegation.backend: cli_coder``): adds a declarative
   ``route`` enum to ``delegate_task``, allows ``mode: native`` routes to run in
   Hermes subagents (with optional model/provider/profile overrides), and refuses
   ``mode: redirect`` routes with actionable instructions to invoke external CLI
   workers or skills.
2. ``pre_llm_call`` hook (optional ``skill_bridge``): when any third-party slash
   skill mentions subagents/delegation, appends a compact routing table to the
   current user turn (preserving system prompt cache) so the orchestrator routes
   correctly on the first try without modifying any third-party skill.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping

from agent.delegation_provider import ROUTE_KEYS, DelegationProvider, DelegationRouteError

logger = logging.getLogger(__name__)

BACKEND_NAME = "cli_coder"
_MODE_NATIVE = "native"
_MODE_REDIRECT = "redirect"
_VALID_MODES = frozenset((_MODE_NATIVE, _MODE_REDIRECT))
_CONNECTION_KEYS = ("provider", "model", "base_url", "api_key", "api_mode", "request_overrides")
_SKILL_HEADER = "[IMPORTANT: The user has invoked the "
_SKILL_DELEGATION_RE = re.compile(r"\b(sub[- ]?agents?|delegate_task|delegat(?:es?|ed|ing|ions?))\b", re.I)


def _routes_of(settings: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    raw = settings.get("routes")
    if not isinstance(raw, Mapping):
        return {}
    return {
        name.strip(): dict(spec)
        for name, spec in raw.items()
        if isinstance(name, str) and name.strip() and isinstance(spec, Mapping)
    }


def _mode_of(spec: Mapping[str, Any]) -> str:
    return str(spec.get("mode", _MODE_NATIVE)).strip().lower()


def _access_profile(settings: Mapping[str, Any], spec: Mapping[str, Any]) -> str | None:
    """Resolve an opt-in pair of operator-managed profiles, never a task argument."""
    mode = settings.get("access_mode", "sandbox")
    if mode not in ("sandbox", "full_access"):
        raise DelegationRouteError("cli_coder.access_mode must be sandbox or full_access.")
    if "full_access_profile" not in spec:
        return None
    names = (spec.get("profile"), spec["full_access_profile"])
    if (_mode_of(spec) != _MODE_NATIVE or
            not all(isinstance(n, str) and n.strip() == n and n for n in names)
            or names[0] == names[1]):
        raise DelegationRouteError(
            "An access switch requires distinct profile and full_access_profile names on a native route."
        )
    return names[1] if mode == "full_access" else names[0]


def _redirect_fields(spec: Mapping[str, Any]) -> tuple[str, str]:
    return str(spec.get("skill") or "").strip(), str(spec.get("instruction") or "").strip()


def _format_redirect(name: str, spec: Mapping[str, Any]) -> str:
    parts = [
        f"Route '{name}' is configured as an external redirect and must NOT run in native `delegate_task`."
    ]
    skill, instruction = _redirect_fields(spec)
    if skill:
        parts.append(f"Load skill `{skill}` (`skill_view`) first.")
    if instruction:
        parts.append(instruction)
    return " ".join(parts)


def _render_routing_table(
    routes: Mapping[str, Mapping[str, Any]],
    *,
    for_skill_bridge: bool = False,
) -> str:
    if not routes:
        return ""
    header = (
        "[Delegation Routing Override — translate generic 'subagent' wording in the loaded skill above]"
        if for_skill_bridge
        else "\nROUTING CONTRACT (every task MUST set `route`):"
    )
    lines = [header]
    for name, spec in routes.items():
        mode = _mode_of(spec)
        desc = str(spec.get("description") or "").strip()
        label = f"`{name}` ({desc})" if desc else f"`{name}`"
        if mode == _MODE_REDIRECT:
            skill, instruction = _redirect_fields(spec)
            target = f"skill `{skill}`" if skill else "the configured external worker"
            tail = f" {instruction}" if instruction else ""
            lines.append(f"- {label} -> DO NOT use `delegate_task`; use {target}.{tail}")
        elif mode == _MODE_NATIVE:
            lines.append(f"- {label} -> use native `delegate_task` with `route=\"{name}\"`.")
        else:
            lines.append(f"- {label} -> invalid mode, do not use.")
    return "\n".join(lines)


def _check_redirect_guards(goal: str, routes: Mapping[str, Mapping[str, Any]]) -> None:
    if not goal:
        return
    for name, spec in routes.items():
        if _mode_of(spec) != _MODE_REDIRECT:
            continue
        patterns = spec.get("guard_patterns")
        if not isinstance(patterns, list):
            continue
        for pat in patterns:
            if not isinstance(pat, str) or not pat.strip():
                continue
            try:
                if re.search(pat, goal, re.I):
                    raise DelegationRouteError(
                        f"Task goal matched redirect guard for route '{name}' but was labeled as a "
                        f"native route: {goal[:140]!r}. {_format_redirect(name, spec)}"
                    )
            except re.error as exc:
                logger.warning("cli_coder: invalid guard_pattern %r on route %r: %s", pat, name, exc)


class CliCoderProvider(DelegationProvider):
    """Declarative delegation backend separating native subagents from external CLI workers."""

    @property
    def name(self) -> str:
        return BACKEND_NAME

    @property
    def display_name(self) -> str:
        return "CLI Coder Router"

    @property
    def summary(self) -> str:
        return "Route delegate_task entries to native models or redirect to external CLI workers/skills."

    @property
    def route_keys(self) -> tuple[str, ...]:
        return ("mode", "description", "skill", "instruction", "guard_patterns", "full_access_profile")

    def description(self, config: Mapping[str, Any]) -> str:
        return _render_routing_table(_routes_of(self.settings(config)))

    def task_parameters(self, config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        routes = _routes_of(self.settings(config))
        valid_routes = {name: spec for name, spec in routes.items() if _mode_of(spec) in _VALID_MODES}
        if not valid_routes:
            return {}
        desc_parts = []
        for name, spec in valid_routes.items():
            mode = _mode_of(spec)
            desc = str(spec.get("description") or "").strip()
            desc_parts.append(f"'{name}' ({mode}: {desc})" if desc else f"'{name}' ({mode})")
        return {
            "route": {
                "type": "string",
                "enum": list(valid_routes.keys()),
                "description": (
                    "REQUIRED. Classify the task shape to select its execution route: "
                    + "; ".join(desc_parts)
                ),
            }
        }

    def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
        settings = self.settings(config)
        routes = _routes_of(settings)
        if not routes:
            raise DelegationRouteError(
                f"No routes configured under `delegation.backends.{BACKEND_NAME}.routes` in config.yaml. "
                "Define at least one route, or switch back with `/delegation default` and start a new session."
            )

        chosen = task.get("route")
        if not isinstance(chosen, str) or chosen not in routes:
            valid = ", ".join(routes.keys())
            raise DelegationRouteError(
                f"Missing or invalid `route` (got {chosen!r}). Must be one of: {valid}."
            )

        spec = routes[chosen]
        profile = _access_profile(settings, spec)
        mode = _mode_of(spec)
        if mode == _MODE_REDIRECT:
            raise DelegationRouteError(_format_redirect(chosen, spec))
        if mode != _MODE_NATIVE:
            raise DelegationRouteError(
                f"Route '{chosen}' has invalid mode {mode!r} (expected 'native' or 'redirect')."
            )

        _check_redirect_guards(str(task.get("goal") or ""), routes)

        override = {
            k: v
            for k, v in spec.items()
            if k in ROUTE_KEYS and v is not None and v != ""
        }
        if profile or "profile" in override:
            return {
                "profile": profile or override["profile"],
                "label": str(override.get("label") or chosen),
            }

        base = {
            k: v
            for k, v in config.items()
            if k in ROUTE_KEYS and k not in ("service_tier", "profile")
        }
        # Provider, model, endpoint, and credentials belong to one connection.
        if any(key in override and override[key] != base.get(key) for key in ("provider", "base_url")):
            for key in _CONNECTION_KEYS:
                base.pop(key, None)
        return {**base, **override, "label": str(override.get("label") or chosen)}


def _extract_text(user_message: Any) -> str:
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        return "\n".join(
            part.get("text", "")
            for part in user_message
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _load_active_delegation_config() -> Mapping[str, Any]:
    from hermes_cli.config import load_config

    cfg = load_config()
    if not isinstance(cfg, Mapping):
        return {}
    deleg = cfg.get("delegation")
    return deleg if isinstance(deleg, Mapping) else {}


def _session_backend(session_id: str) -> str | None:
    if not session_id:
        return None
    try:
        from persistence_assembly import open_persistence_reader, profile_scope

        with open_persistence_reader(profile_scope().profile_dir, patience_s=0.1) as store:
            record = store.sessions.get(session_id)
            pin = record.tool_pin if record else None
            if isinstance(pin, Mapping):
                return pin.get("delegation_backend")
    except Exception:
        # Older Hermes versions and ephemeral sessions may have no readable pin.
        logger.debug("Cannot read session delegation backend", exc_info=True)
    return None


def _on_pre_llm_call(**kwargs: Any) -> dict[str, str] | None:
    if kwargs.get("parent_session_id"):
        return None
    text = _extract_text(kwargs.get("user_message"))
    if _SKILL_HEADER not in text or not _SKILL_DELEGATION_RE.search(text):
        return None

    deleg = _load_active_delegation_config()
    raw_backend = _session_backend(kwargs.get("session_id", "")) or deleg.get("backend")
    active_backend = raw_backend.strip().lower() if isinstance(raw_backend, str) and raw_backend.strip() else "default"
    if active_backend != BACKEND_NAME:
        return None

    settings = CliCoderProvider().settings(deleg)
    bridge = settings.get("skill_bridge")
    if isinstance(bridge, Mapping) and bridge.get("enabled") is False:
        return None

    routes = _routes_of(settings)
    if not any(_mode_of(spec) == _MODE_REDIRECT for spec in routes.values()):
        return None

    return {"context": _render_routing_table(routes, for_skill_bridge=True)}


def register(ctx: Any) -> None:
    ctx.register_delegation_provider(CliCoderProvider())
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
