---
status: proposed
date: 2026-11-25
deciders: Damarrion Morgan-Harper (DIIZZY)
scope: profiles, configuration, secrets, setup, skills, MCP and plugin loading, updates
parent: 0001-federated-daex-cluster-architecture.md
---

# ADR-0004: Profiles, secrets, setup and extensions

ADR-0001 requires that the open-source repo install cleanly without the operator's personal detail, and that the end state is a packaged install with updates. This ADR defines the machinery: where configuration and state live, how secrets are stored, how a new user sets up, how capability is added without growing the core, and how updates work.

## Context

Today (from the audit):

- **Secrets are plaintext in `.env`.** `.env.example` lists provider and platform tokens (Discord, Hugging Face, Google OAuth and others) next to ordinary settings such as the local model URL and embedding dimensions. Telegram settings are still listed but are no longer used.
- **Personal detail is in core.** The operator's name is hardcoded about 55 times across 10 files, and personal workflows (email, calendar, spam, job tracking) start in the entrypoint.
- **Setup is manual.** Google token generation is a separate script, the host Councilor needs its own venv, the desktop daemon has another, and the container image has a third.
- **Extension means editing core.** New tools are added to `tools.py` and the capability catalog.

On this machine the keyring picture is mixed: the `keyring` Python package is not installed, there is no GNOME keyring, and KDE's KWallet is present and reachable through its Secret Service compatibility interface. A wallet normally unlocks only after the user logs in, so a systemd user service that starts early cannot read from it yet.

Hermes (`~/.hermes/hermes-agent`) is the reference for the shape of the answer: behaviour in `config.yaml`, `.env` for secrets only, isolated profiles, `setup`, `doctor`, `update` and `backup` commands, pluggable secret sources (Bitwarden, 1Password), and a "footprint ladder" that prefers a skill or plugin over a new core tool. This ADR borrows those patterns. No Hermes code is copied.

## Decision drivers

- A stranger can install it and none of the operator's personal detail comes along.
- No plaintext secrets at rest, and none in prompts or logs.
- Works on a desktop with a keyring and on a headless server without one.
- Extending the system does not mean editing the core.
- Updates are safe: backed up, migrated, and reversible.

## Decisions

### 1. DAEX home and profiles

Everything the runtime stores lives under one home directory, `~/.daex` by default, overridable with `DAEX_HOME`. A **profile** is an isolated instance inside it (`~/.daex/profiles/<name>/`). The default profile name is `default`. Profiles are independent: separate config, persona pool, device records, memory, event log, skills and plugins. A profile is selected with `DAEX_PROFILE` or `--profile`.

A profile contains:

| Path | Contents |
|---|---|
| `config.yaml` | Behaviour: providers, routing and cost mode, approvals policy, enabled surfaces, network binding |
| `personas.yaml` | The persona pool, project-lead gating, feature-lead domains, designation codes (see the persona draft) |
| `devices.yaml` | Device records for remote clients (ADR-0003) |
| `mcp.yaml` | MCP server declarations |
| `skills/`, `plugins/` | Profile-local skills and plugins |
| `data/` | SQLite databases (memory, transcript, event log, task registry) |
| `operator.md` | The operator's own persona text and name |

The core never contains the operator's name or personal prompts. They live in the profile's `operator.md`. The open-source repository ships a neutral `default` profile template with neutral persona names. The operator's own profile overrides it.

### 2. Configuration versus secrets

- **Behaviour goes in `config.yaml`.** New non-secret settings do not become environment variables.
- **Secrets never go in `config.yaml`.** The config refers to a secret by name (`secret: providers/anthropic`) and the secret store resolves it.
- Environment variables are limited to selecting the home and profile (`DAEX_HOME`, `DAEX_PROFILE`) and to overrides in CI.
- The config file is validated against a schema when loaded, and `daex doctor` reports problems in plain language.

Illustrative shape, not final:

```yaml
routing:
  cost_mode: balanced          # economy | balanced | performance
  local_endpoint: http://127.0.0.1:8080/v1
providers:
  claude: { runner: cli }
  gemini: { runner: cli }
  openai: { runner: api, secret: providers/openai }
approvals:
  default: strict
  expire_after: 30m
  allow:
    - { tool: read_file }
    - { tool: git_status, project: "*" }
surfaces:
  tui: { enabled: true }
  discord: { enabled: true, secret: surfaces/discord }
network:
  bind: [localhost, tailnet]
```

### 3. The secret store

Secrets are held by a store with pluggable backends, tried in order:

1. **OS keyring** through the Secret Service interface on Linux (which covers GNOME keyring and KWallet), Keychain on macOS and Credential Locker on Windows, namespaced `daex/<profile>/...`.
2. **Encrypted file** for headless machines or when no keyring is reachable. It is encrypted with a key held outside the file, and the key's storage is decided in implementation (a passphrase, or systemd's encrypted credentials mechanism, to be evaluated).
3. **External sources** such as Bitwarden or 1Password, as optional later backends.
4. **Environment** only as a CI override.

Rules:

- **Secrets are injected in memory at dispatch.** The privileged process resolves a secret and passes it to one child process for one task. It is never written to disk, config, logs or the event log.
- **Secrets are redacted** from tool output, transcripts and anything sent to a model.
- **Provider CLIs keep their own login.** The Claude, Gemini and OpenAI CLIs authenticate however their vendors intend. DAEX does not read, copy or move their tokens. This is also how ToS-compliant use is kept.
- **Early-start problem.** A service that starts before the keyring is unlocked must not crash. It retries with backoff and reports "waiting for secrets" through the Portal. For unattended headless use, the encrypted-file backend is the supported path.
- **Migration.** `daex secrets import-env <file>` moves an existing `.env` into the store and then tells the operator to delete the file. Nothing is deleted automatically.

### 4. Setup, health and lifecycle commands

`daex setup` is an interactive wizard that:

- detects a local OpenAI-compatible endpoint (llama.cpp, Ollama) and installed provider CLIs;
- stores keys through the secret store;
- writes `config.yaml` with a strict default approvals policy;
- installs the systemd user units for the core and Portal;
- ends by running `daex doctor`.

Other commands: `daex doctor` (config, secrets, endpoints, units, ports, versions), `daex secrets`, `daex profile`, `daex backup` and `daex restore`, `daex update`, and `daex approvals` (propose allowlist entries from approval history, in the style of Hermes). Each command is a thin layer over the same library functions the TUI and other clients can call.

### 5. Extensions: skills, MCP servers, plugins

The core stays small. New capability follows a ladder, taking the first rung that works:

1. **A skill.** A Markdown file with frontmatter (name, description) that is loaded on demand into context. The same format works in the Kotlin app.
2. **An MCP server.** Declared in `mcp.yaml` as a stdio or HTTP server. Its tools are namespaced, and each server's tools are granted through the approvals policy.
3. **A plugin.** A Python package that adds an adapter (surface), a runner (provider), or a persona pack. Plugins are discovered from the profile's `plugins/` directory or through a package entry point group, and the core never imports personal code.
4. **A new core tool.** Only when nothing above can do the job and it is broadly useful.

Which tools a session sees is fixed when the session starts, so the system prompt and tool list stay cache-stable. Changes to skills, servers or plugins take effect from the next session.

### 6. Packaging and updates

- The runtime installs as a Python application with `uv`, with dependencies pinned to a lockfile and given upper bounds.
- The TUI ships as a compiled standalone binary if the OpenTUI build works (ADR-0001), otherwise as a separate download that setup fetches.
- `daex update` checks for a release, takes a backup of the profile, installs the new version, runs numbered migrations for config and databases, restarts the units, and runs `daex doctor`. If the check fails it rolls back to the backup and the previous version.
- Config and database schemas carry version numbers. Migrations are forward-only and always preceded by a backup.
- Release channels: `stable` and `dev`.

## Options considered

- **Keep `.env`** (rejected): plaintext at rest and mixes secrets with behaviour.
- **OS keyring only** (rejected): fails on headless machines and before login on desktops.
- **External secret manager only** (rejected): adds a mandatory third-party dependency. It stays as an optional backend.
- **Environment variables for all config** (rejected): scatters behaviour across invisible settings and does not validate.
- **XDG directories instead of `~/.daex`** (deferred): cleaner on Linux but harder to explain across platforms. Revisit before the first public release.

## Consequences

Positive: a clean public repo, no plaintext secrets, an obvious place for every kind of data, and extension without core edits.

Negative and risks:
- A keyring dependency to add (the `keyring` package is not installed here today).
- Early-boot ordering with an unlocked wallet needs real testing.
- Backward-incompatible config changes need migrations, which are code to maintain.
- Plugins can run arbitrary code, so installing one is a trust decision that `doctor` should surface.

## Phase 1 slice

Only this is required to unblock Phase 1:

- The home and profile layout, with the `default` template and the operator's profile.
- The config loader with schema validation, and `operator.md` loading so no personal detail is in core.
- The secret store with the OS-keyring backend and the encrypted-file fallback, and `daex secrets import-env`.
- Minimal `daex setup` (detect local endpoint, one provider CLI, store a key, write config, install the unit) and minimal `daex doctor`.
- Skill loading and basic stdio MCP loading.

Deferred: `daex update`, `backup` and `restore`, plugin entry points beyond a stub, external secret backends, and `daex approvals` mining.

## Open questions

- **Home location:** decided, `~/.daex`. XDG may be revisited before the first public release.
- **Names:** decided for now. The repository stays Icarus, and `daex` is the package and command. The Android app lives in a separate repository named DAEX, so the command name and that repository's name coincide on purpose.
- **Encrypted-file key storage** for headless use: leaning towards systemd-managed encrypted credentials. To be verified in Phase 1.
- **Per-project directory:** `<project>/.daex/`, defined in ADR-0002.
