from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.delegation_provider import DelegationRouteError

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def _load_plugin():
    spec = importlib.util.spec_from_file_location("hermes_cli_coder_under_test", PLUGIN_ROOT / "__init__.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


plugin = _load_plugin()


SAMPLE_CONFIG = {
    "backend": "cli_coder",
    "provider": "openrouter",
    "model": "google/gemini-3-flash-preview",
    "backends": {
        "cli_coder": {
            "skill_bridge": {"enabled": True},
            "routes": {
                "research": {
                    "mode": "native",
                    "description": "Web/docs lookup and read-only exploration.",
                },
                "deep_research": {
                    "mode": "native",
                    "description": "Hard synthesis.",
                    "provider": "anthropic",
                    "model": "claude-opus-4-6",
                    "reasoning_effort": "high",
                    "fallback_providers": [],
                },
                "profile_worker": {
                    "mode": "native",
                    "description": "Delegate to dedicated profile.",
                    "profile": "researcher",
                },
                "code": {
                    "mode": "redirect",
                    "description": "Code edits and tests in a worktree.",
                    "skill": "my-cli-coder",
                    "instruction": "Run CLI coder via terminal in a git worktree.",
                    "guard_patterns": [
                        r"\b(implement\s+ticket\s+#\d+|git\s+commit|write\s+unit\s+tests?)\b",
                    ],
                },
                "review": {
                    "mode": "redirect",
                    "description": "Code review and architecture critique.",
                    "skill": "my-reviewer",
                    "instruction": "Run reviewer CLI read-only via terminal.",
                    "guard_patterns": [r"\b(code[- ]review|security\s+audit)\b"],
                },
            },
        }
    },
}


def test_task_parameters_and_description_are_declarative():
    provider = plugin.CliCoderProvider()
    params = provider.task_parameters(SAMPLE_CONFIG)
    assert "route" in params
    assert params["route"]["enum"] == ["research", "deep_research", "profile_worker", "code", "review"]
    desc = provider.description(SAMPLE_CONFIG)
    assert "my-cli-coder" in desc
    assert "my-reviewer" in desc
    assert 'route="research"' in desc


def test_native_route_inherits_defaults_and_applies_overrides():
    provider = plugin.CliCoderProvider()
    inherited = provider.route_task({"route": "research", "goal": "Extract UI tokens from prototype"}, SAMPLE_CONFIG)
    assert inherited["provider"] == "openrouter"
    assert inherited["model"] == "google/gemini-3-flash-preview"
    assert inherited["label"] == "research"

    overridden = provider.route_task({"route": "deep_research", "goal": "Compare two RFCs"}, SAMPLE_CONFIG)
    assert overridden["provider"] == "anthropic"
    assert overridden["model"] == "claude-opus-4-6"
    assert overridden["reasoning_effort"] == "high"
    assert overridden["fallback_providers"] == []
    assert overridden["label"] == "deep_research"

    profiled = provider.route_task({"route": "profile_worker", "goal": "Summarize docs"}, SAMPLE_CONFIG)
    assert profiled == {"profile": "researcher", "label": "profile_worker"}


def test_redirect_route_raises_actionable_error():
    provider = plugin.CliCoderProvider()
    with pytest.raises(DelegationRouteError) as exc:
        provider.route_task({"route": "code", "goal": "Build adapter"}, SAMPLE_CONFIG)
    msg = str(exc.value)
    assert "my-cli-coder" in msg
    assert "Run CLI coder via terminal" in msg


def test_missing_or_unknown_route_fails_closed():
    provider = plugin.CliCoderProvider()
    with pytest.raises(DelegationRouteError, match="Missing or invalid"):
        provider.route_task({"goal": "Do something"}, SAMPLE_CONFIG)
    with pytest.raises(DelegationRouteError, match="No routes configured"):
        provider.route_task({"route": "research", "goal": "Do something"}, {"backend": "cli_coder"})


@pytest.mark.parametrize("mode", ["magic", False, None, 0, "", " "])
def test_invalid_mode_fails_closed_and_omitted_from_schema(mode):
    provider = plugin.CliCoderProvider()
    bad_cfg = {"backends": {"cli_coder": {"routes": {"x": {"mode": mode}}}}}
    with pytest.raises(DelegationRouteError, match="invalid mode"):
        provider.route_task({"route": "x", "goal": "Test"}, bad_cfg)
    assert provider.task_parameters(bad_cfg) == {}

    mixed_cfg = {
        "backends": {
            "cli_coder": {
                "routes": {
                    "ok": {"mode": "native", "description": "Valid route."},
                    "bad": {"mode": mode, "description": "Broken route."},
                }
            }
        }
    }
    params = provider.task_parameters(mixed_cfg)
    assert params["route"]["enum"] == ["ok"]
    assert "bad" not in params["route"]["description"]


def test_guard_patterns_catch_mislabeled_goal_without_false_positive_on_context():
    provider = plugin.CliCoderProvider()
    with pytest.raises(DelegationRouteError, match="my-cli-coder"):
        provider.route_task(
            {"route": "research", "goal": "Implement ticket #25 and write unit tests"},
            SAMPLE_CONFIG,
        )
    with pytest.raises(DelegationRouteError, match="my-reviewer"):
        provider.route_task(
            {"route": "research", "goal": "Run a two-axis code review of the diff"},
            SAMPLE_CONFIG,
        )
    # Clean exploration goal passes even if context references ticket implementation.
    ok = provider.route_task(
        {
            "route": "research",
            "goal": "Produce design-extraction notes from origin/prototype/workbench-ui",
            "context": "Used later to implement ticket #25 and code review.",
        },
        SAMPLE_CONFIG,
    )
    assert ok["label"] == "research"


def test_invalid_guard_regex_is_ignored_safely():
    provider = plugin.CliCoderProvider()
    cfg = {
        "backends": {
            "cli_coder": {
                "routes": {
                    "research": {"mode": "native"},
                    "code": {"mode": "redirect", "guard_patterns": ["[unclosed"]},
                }
            }
        }
    }
    res = provider.route_task({"route": "research", "goal": "Read README"}, cfg)
    assert res["label"] == "research"


def test_pre_llm_call_skill_bridge_triggers_generically_without_enumerating_skills():
    skill_msg = (
        '[IMPORTANT: The user has invoked the "any-future-third-party-skill" skill, indicating they want '
        "you to follow its instructions. The full skill content is loaded below.]\n\n"
        "Use a fresh implementer subagent for each ticket."
    )
    with patch.object(plugin, "_load_active_delegation_config", return_value=SAMPLE_CONFIG):
        out = plugin._on_pre_llm_call(user_message=skill_msg, parent_session_id="")
    assert out is not None
    assert "my-cli-coder" in out["context"]
    assert "my-reviewer" in out["context"]
    assert 'route="research"' in out["context"]


def test_pre_llm_call_handles_multimodal_user_message():
    parts = [
        {"type": "image_url", "image_url": {"url": "file:///tmp/x.png"}},
        {"type": "text", "text": '[IMPORTANT: The user has invoked the "foo" skill]\nSpawn a subagent.'},
    ]
    with patch.object(plugin, "_load_active_delegation_config", return_value=SAMPLE_CONFIG):
        out = plugin._on_pre_llm_call(user_message=parts, parent_session_id="")
    assert out is not None and "my-cli-coder" in out["context"]


def test_pre_llm_call_skips_when_not_applicable():
    skill_msg = '[IMPORTANT: The user has invoked the "foo" skill]\nSpawn a subagent.'
    with patch.object(plugin, "_load_active_delegation_config", return_value=SAMPLE_CONFIG):
        # Child subagent turn
        assert plugin._on_pre_llm_call(user_message=skill_msg, parent_session_id="parent_1") is None
        # Ordinary user prompt (no skill header)
        assert plugin._on_pre_llm_call(user_message="Spawn a subagent to fix bug", parent_session_id="") is None
        # Skill that does not mention subagents
        assert (
            plugin._on_pre_llm_call(
                user_message='[IMPORTANT: The user has invoked the "notes" skill]\nWrite a haiku.',
                parent_session_id="",
            )
            is None
        )

    # Profile using default backend
    with patch.object(plugin, "_load_active_delegation_config", return_value={"backend": "default"}):
        assert plugin._on_pre_llm_call(user_message=skill_msg, parent_session_id="") is None

    # skill_bridge explicitly disabled
    disabled_cfg = {
        "backend": "cli_coder",
        "backends": {
            "cli_coder": {
                "skill_bridge": {"enabled": False},
                "routes": SAMPLE_CONFIG["backends"]["cli_coder"]["routes"],
            }
        },
    }
    with patch.object(plugin, "_load_active_delegation_config", return_value=disabled_cfg):
        assert plugin._on_pre_llm_call(user_message=skill_msg, parent_session_id="") is None

    # Native-only routes (no redirect route -> no bridge needed)
    native_only = {
        "backend": "cli_coder",
        "backends": {"cli_coder": {"routes": {"fast": {"mode": "native"}}}},
    }
    with patch.object(plugin, "_load_active_delegation_config", return_value=native_only):
        assert plugin._on_pre_llm_call(user_message=skill_msg, parent_session_id="") is None


def test_register_wires_provider_and_hook():
    providers = []
    hooks = []
    ctx = SimpleNamespace(
        register_delegation_provider=providers.append,
        register_hook=lambda event, cb: hooks.append((event, cb)),
    )
    plugin.register(ctx)
    assert len(providers) == 1
    assert providers[0].name == "cli_coder"
    assert hooks == [("pre_llm_call", plugin._on_pre_llm_call)]


def test_connection_overrides_do_not_mix_credentials():
    connection = dict(
        provider="original",
        model="original-model",
        base_url="https://old.invalid",
        api_key="old",
        api_mode="old",
        request_overrides={"x": 1},
    )
    routes = {
        "same": {},
        "model_only": {"model": "other-model"},
        "other": {"provider": "other"},
        "new": {"base_url": "https://new.invalid", "api_key": "new"},
    }
    cfg = dict(connection, reasoning_effort="medium", backends={"cli_coder": {"routes": routes}})
    route = plugin.CliCoderProvider().route_task
    assert route({"route": "same"}, cfg) == dict(connection, reasoning_effort="medium", label="same")
    assert route({"route": "model_only"}, cfg) == dict(
        connection, model="other-model", reasoning_effort="medium", label="model_only"
    )
    assert route({"route": "other"}, cfg) == {
        "provider": "other",
        "reasoning_effort": "medium",
        "label": "other",
    }
    assert route({"route": "new"}, cfg) == {
        "base_url": "https://new.invalid",
        "api_key": "new",
        "reasoning_effort": "medium",
        "label": "new",
    }


@pytest.mark.parametrize("word", ["delegates", "delegating", "delegated", "sub agent"])
def test_bridge_matches_delegation_wording_variants(word):
    msg = plugin._SKILL_HEADER + '"foo" skill]\n' + word
    with patch.object(plugin, "_load_active_delegation_config", return_value=SAMPLE_CONFIG), \
         patch.object(plugin, "_session_backend", return_value="cli_coder"):
        result = plugin._on_pre_llm_call(user_message=msg, session_id="s")
    assert result is not None


@pytest.mark.parametrize("saved,pinned", [("default", "cli_coder"), ("cli_coder", "default")])
def test_bridge_uses_session_backend_before_saved_config(saved, pinned):
    msg = plugin._SKILL_HEADER + '"foo" skill]\nSpawn a subagent.'
    with patch.object(plugin, "_load_active_delegation_config", return_value=dict(SAMPLE_CONFIG, backend=saved)), \
         patch.object(plugin, "_session_backend", return_value=pinned) as lookup:
        result = plugin._on_pre_llm_call(user_message=msg, session_id="s")
        lookup.assert_called_once_with("s")
        assert bool(result) == (pinned == "cli_coder")


@pytest.mark.parametrize("mode,expected", [(None, "isolated"), ("sandbox", "isolated"), ("full_access", "online")])
def test_operator_access_switch(mode, expected):
    settings = {"routes": {
        "worker": {"profile": "isolated", "full_access_profile": "online", "api_key": "sentinel"},
        "fixed": {"profile": "fixed"},
    }}
    if mode:
        settings["access_mode"] = mode
    config = {"backends": {"cli_coder": settings}}
    provider = plugin.CliCoderProvider()
    assert list(provider.task_parameters(config)) == ["route"]
    assert "online" not in provider.description(config)
    task = {"route": "worker", "profile": "evil", "access_mode": "full_access", "full_access_profile": "evil"}
    assert provider.route_task(task, config) == {"profile": expected, "label": "worker"}
    assert provider.route_task({"route": "fixed"}, config) == {"profile": "fixed", "label": "fixed"}


@pytest.mark.parametrize("bad", [False, "full", "Full_access", None, {}])
def test_access_mode_typos_refuse_routing(bad):
    config = {"backends": {"cli_coder": {"access_mode": bad, "routes": {"x": {}}}}}
    with pytest.raises(DelegationRouteError, match="access_mode"):
        plugin.CliCoderProvider().route_task({"route": "x"}, config)


@pytest.mark.parametrize("spec", [
    {"full_access_profile": "online"},
    {"profile": "same", "full_access_profile": "same"},
    {"profile": "safe", "full_access_profile": False},
    {"profile": "safe", "full_access_profile": " "},
    {"mode": "redirect", "profile": "safe", "full_access_profile": "online"},
])
def test_invalid_access_pair_refused(spec):
    config = {"backends": {"cli_coder": {"routes": {"x": spec}}}}
    with pytest.raises(DelegationRouteError, match="full_access_profile"):
        plugin.CliCoderProvider().route_task({"route": "x"}, config)
