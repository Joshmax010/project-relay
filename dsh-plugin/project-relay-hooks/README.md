# project-relay-hooks

DSH plugin for Project Relay: automatically capture session cards at turn stops and stages.

## About Project Relay

Project Relay is an **agent-aware project memory system** that captures session summaries in Git, enabling agents to:

- Resume projects across DSH instances, browsers, and conversations
- Maintain a persistent memory indexed by agent, session, and project
- Automatically archive conversation cards with cost tracking
- Exchange project context with other agents and harnesses

The plugin is **self-contained**: it bundles the complete skill runtime (`relay.py`, templates, and documentation), so a single `dsh plugin add` installation gives you the full Project Relay feature set.

## Installation

### Quick Start (DSH 0.2.0+)

Add this plugin to your profile:

```bash
dsh plugin --profile <profile> add <path/to/plugin>
```

Or use the DSH UI: **Settings** → **Plugins** → **Add Plugin** → select the plugin directory.

### What This Installs

- **DSH plugin hook**: automatically captures session cards at turn stops and stages
- **Skill runtime**: `relay.py` and supporting scripts
- **Documentation**: guides and architecture references in `references/`
- **Templates**: session card templates in `assets/template-v2/`
- **Configuration**: default agent name and staging interval

## Usage

### Automatic Session Card Capture

Once installed, the plugin automatically:

1. **At turn stop**: captures the latest assistant message as a session card
2. **At stage intervals**: creates a checkpoint card every N turns (default: every 10 turns)
3. **Files**: writes cards to `.project-relay/agents/<agent>/sessions/card-*.md`

### Manual Commands

The plugin ships a `relay` command shim (`bin/relay.js`) that forwards to the
bundled `scripts/relay.py`, so no separate Python install is required. Two ways
to run it:

**1. Through the plugin's own bin** (works right after `dsh plugin add`):

```bash
node <plugin-dir>/bin/relay.js init
node <plugin-dir>/bin/relay.js resume
node <plugin-dir>/bin/relay.js doctor
```

**2. As a bare `relay` command**, if your package manager linked the bin:

```bash
relay init              # Initialize a project archive
relay resume            # Resume a project; browse sessions and costs
relay doctor            # Health check: archive integrity, schema version, costs
relay export-zip        # Export archive as zip
relay import-zip        # Import archive from zip
relay hook stop         # (called by plugin at turn stop)
relay hook stage        # (called by plugin at stage intervals)
```

The shim needs Python 3.8+ on `PATH`. Set `DSH_PYTHON` to point at a specific
interpreter. If you prefer a standalone CLI, `pip install project-relay` also
provides `relay`.

For full CLI docs, see [SKILL.md](./SKILL.md).

## Configuration

Configure the plugin in `dsh.profile.yml` or via DSH UI:

```yaml
bundles:
  - bundle: '@local/project-relay-hooks'
    config:
      agent: deepseek-harness           # Agent name in session cards
      stageEveryTurns: 10               # Stage interval (turns)
```

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `agent` | string | `deepseek-harness` | Agent identity in captured cards |
| `stageEveryTurns` | number | `10` | Create checkpoint card every N turns |

## Technical Details

### Events

The plugin listens to two DSH events:

- **`agent/turn-stopping`**: fires at every turn stop → calls `relay hook stop`
- **`session/event` (turn/end)**: fires when a turn completes → calls `relay hook stage` on interval

### Session Card Format

Cards are stored as Markdown with JSON header:

```markdown
---json
{
  "version": "1",
  "seq": 1,
  "event_id": "turn-123",
  "captured_at": "2026-11-28T12:34:56Z",
  "agent": "deepseek-harness",
  "session": "sess-abc123",
  "stage": "session-end",
  "semantic_chars": 450,
  "char_cap": 3000,
  "redacted_count": 2
}
---

## Session Summary

...card text here...
```

### Cost Tracking

The plugin records cost metrics in `.project-relay/stats/session-card.jsonl`:

```json
{"at": "2026-11-28T12:34:56Z", "agent": "deepseek-harness", "event": "session-card", "detail": "card-0001"}
```

Use `relay resume` to view total costs and monthly soft-cap status (default: 200,000 chars/month).

### Backward Compatibility

The plugin first looks for `relay.py` in its own bundle, then in user skill directories:

1. Plugin bundle: `<plugin>/scripts/relay.py` ✓ (self-contained)
2. Project: `.dsh/skills/project-relay/scripts/relay.py`
3. User home: `~/.dsh/skills/project-relay/scripts/relay.py`

## Compatibility

| Feature | DSH 0.2.0 | DSH 0.2.1 | DSH 0.2.2 |
|---------|-----------|-----------|-----------|
| Session capture | ✓ | ✓ | ✓ |
| Stage checkpoints | ✓ | ✓ | ✓ |
| Cost tracking | ✓ | ✓ | ✓ |
| Config schema | ✓ | ✓ | ✓ |

## Troubleshooting

### Plugin shows as enabled but no cards are created

1. Check that the plugin loaded on DSH restart:
   - **Settings** → **Plugins** → verify "Project Relay 钩子" is enabled
   - Check DSH logs: `dsh logs --profile <profile>`

2. Verify plugin can find `relay.py`:
   - Check plugin directory structure: should have `scripts/relay.py`
   - Or ensure `~/.dsh/skills/project-relay/scripts/relay.py` exists

3. Run a test turn and check the archive:
   - `.project-relay/agents/<agent>/sessions/` should have `card-*.md` files

### "Cannot find relay.py"

Install the full skill in your user skills directory:

```bash
# Download/unzip the skill release
unzip project-relay-dsh-skill-v0.3.0.zip -d ~/.dsh/skills/

# Or reinstall the plugin
dsh plugin --profile <profile> remove @local/project-relay-hooks
dsh plugin --profile <profile> add <path/to/updated/plugin>
```

## References

- [Project Relay SKILL.md](./SKILL.md) — full CLI and architecture
- [DSH Plugin Integration Guide](./references/dsh-plugin-integration.md) — event details and troubleshooting
- [v2 Architecture](./references/v2-foundation.md) — archive format and design

## License

MIT © Josh
