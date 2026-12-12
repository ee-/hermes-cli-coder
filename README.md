# hermes-cli-coder

Declarative delegation router for [Hermes Agent](https://github.com/NousResearch/hermes-agent) (`>=0.22.5`).

Route `delegate_task` entries to **native Hermes subagents** (with optional per-route model/provider/profile overrides) or **redirect coding & review tasks to external CLI agents** (Codex CLI, Claude Code, Antigravity, OpenCode, Aider, etc.) — **without editing or enumerating any third-party skills**.

## Why

Third-party workflow skills (`/implement-spec`, `/code-review`, `/tdd`, etc.) are injected into the current user turn and tell the agent to *"spawn an implementer/reviewer subagent"*. Even if `SOUL.md` says to use an external CLI coder, models reach for the built-in `delegate_task` tool because:

1. Third-party skill wording sits at the bottom of the prompt (higher recency than `SOUL.md`).
2. `delegate_task` is a 1-step tool in `tools[]` with no routing constraint.

Editing third-party skills does not scale. `hermes-cli-coder` solves it structurally using two official Hermes extension points:

- **`DelegationProvider` (`delegation.backend: cli_coder`)**: injects your declarative `route` enum and routing table directly into `delegate_task`'s own schema/description (prompt-cache safe), lets `mode: native` routes execute normally, and refuses `mode: redirect` routes via `DelegationRouteError` with actionable redirect instructions.
- **`pre_llm_call` (`skill_bridge`)**: whenever *any* slash-invoked skill mentions subagents/delegation, appends a compact routing translation to the current user turn (never touching the system prompt, so prompt caching stays intact). Automatically scoped to profiles whose `delegation.backend` is `cli_coder`.

## Install

```sh
hermes plugins install https://github.com/ee-/hermes-cli-coder --enable
hermes config set delegation.backend cli_coder
```

Then add `delegation.backends.cli_coder.routes` to your profile's `config.yaml`.

## Configuration

Every route under `delegation.backends.cli_coder.routes` becomes a value in the `route` enum on `delegate_task`. Nothing is hardcoded — pick any route names and external skills you use.

```yaml
delegation:
  backend: cli_coder
  backends:
    cli_coder:
      skill_bridge:
        enabled: true          # default: true (fires only when >=1 redirect route exists)
      routes:
        research:
          mode: native         # runs in Hermes native delegate_task
          description: "Web/docs research, read-only exploration, tracker ops, git merges."
          # Optional Hermes ROUTE_KEYS overrides (omit to inherit delegation.* / parent):
          # provider: openrouter
          # model: google/gemini-3-flash-preview
          # reasoning_effort: medium
          # fallback_providers: []
          # profile: researcher

        code:
          mode: redirect       # refused by delegate_task -> redirects to external CLI/skill
          description: "Writing/editing code, tests, bugfixes in a git worktree."
          skill: claude-code   # optional: skill name to load via skill_view
          instruction: "Run `claude -p` in an isolated git worktree via `terminal`."
          guard_patterns:      # optional: regexes checked against task `goal` if mislabeled as native
            - '\b(implement\s+(ticket|issue|feature|#\d+)|write\s+(the\s+)?(code|tests?)|git\s+commit)\b'
```

See [`examples/`](examples/) for complete setups:
- [`examples/codex-and-gemini.yaml`](examples/codex-and-gemini.yaml)
- [`examples/claude-code-and-opus.yaml`](examples/claude-code-and-opus.yaml)
- [`examples/multi-model-only.yaml`](examples/multi-model-only.yaml)

### Temporarily bypass

Run `/delegation default` in chat or `hermes config set delegation.backend default`.

## Route fields reference

| Field | Applies to | Description |
|---|---|---|
| `mode` | all | `native` (default) or `redirect` |
| `description` | all | Shown to the model in `delegate_task` schema and `skill_bridge` |
| `skill` | `redirect` | Optional Hermes skill name the model should load with `skill_view` |
| `instruction` | `redirect` | Actionable dispatch instructions shown in `DelegationRouteError` and `skill_bridge` |
| `guard_patterns` | `redirect` | Optional list of case-insensitive regexes checked against `goal` when the model picks a `native` route |
| `provider`, `model`, `base_url`, `api_key`, `api_mode`, `request_overrides`, `reasoning_effort`, `service_tier`, `fallback_providers`, `profile`, `label` | `native` | Standard Hermes `DelegationProvider` route overrides |

## Development

```sh
pytest
hermes plugins validate . --json
```
