# hermes-cli-coder

Route Hermes `delegate_task` calls to native workers or redirect them to an external CLI.
Requires Hermes Agent 0.22.5 or later. No additional runtime dependencies.

## Install

```sh
hermes plugins install https://github.com/ee-/hermes-cli-coder --enable
```

## Configure

Merge this into your profile’s `config.yaml`, then start a new session.

```yaml
delegation:
  backend: cli_coder
  backends:
    cli_coder:
      routes:
        research:
          mode: native
          description: Read-only research and code exploration.
        code:
          mode: redirect
          description: Implementation and tests.
          instruction: Run the external coding CLI in an isolated git worktree.
          guard_patterns:
            - '\b(write code|implement a feature)\b'
```

Each task must select a configured `route`.

- `native` (default) runs in Hermes. Set `provider` and `model` to override defaults, or `profile` to use a separate Hermes profile.
- `redirect` refuses native execution and returns the instruction (and optional `skill` name to load) to the calling agent. The plugin never launches a CLI itself. Optional `guard_patterns` match native task goals case-insensitively.
- `skill_bridge` (`enabled: true` by default) appends the routing table to slash-invoked skill turns that mention subagents or delegation whenever redirect routes exist. Set `skill_bridge.enabled: false` to turn it off.

See [examples](examples/) for more configurations. To disable routing, set `delegation.backend` to `default` and start a new session.

## License

[MIT](LICENSE)

## Worker access

[Access example](examples/access.yaml) · [Runtime boundaries and validation](docs/worker-access.md)

Set `delegation.backends.cli_coder.access_mode` to `sandbox` (default) or `full_access`.
A native route with a `full_access_profile` selects that separate operator-provisioned
profile in full mode and its normal `profile` otherwise. Unpaired routes keep their
existing policy. A task cannot change modes. Start new sessions after changing policy.

The switch selects profiles. Configure the actual network, filesystem, approval and
tool policy in both profiles before use. The router never grants OS privileges or
copies secrets. Keep both profiles isolated from the gateway's credentials.
A connected profile can mount approved MCP tools while retaining its terminal sandbox.
