# share-mem

Share Markdown notes across Claude Code, Cursor, Codex, GitHub Copilot, Gemini CLI
and other tools that can read files and run Python. No model API or extra packages
are required. Agents in one checkout use the same notes. Teammates exchange notes
through Confluence Cloud.

This is a shared notebook, not a transcript exporter. It does not import an agent's
private memory, conversation history or rules. Local recall works without Confluence.

## Install in a project

Clone once. From the root of a trusted project, install only the agents you use:

```bash
git clone https://github.com/raj-codal/share-mem ~/share-mem
python3 ~/share-mem/scripts/install.py --agents cursor claude codex copilot gemini
```

By default, all agents use the original Claude Code layout, `share-mem/<author>/<slug>`.
Existing teams need no migration. `--legacy` remains an alias for this default.
Omit `--agents` for CLI only.

To keep an unrelated project separate, add `--project my-app` when installing.
This uses `share-mem--my-app/<author>/<slug>` instead. Project IDs are lowercase
letters, digits, `_` and `-`, starting with a letter or digit (maximum 64 characters).

The installer creates `.share-mem/` with its own Git ignore file, namespace,
sync script and `memory/` folder. No network calls are made. Each selected
agent gets the same instructions in its own project file:

- Cursor: `.cursor/rules/share-mem.mdc` (always applied; customize the filename with `--cursor-rule 06-share-mem.mdc`)
- Claude Code: `.claude/CLAUDE.md`
- Codex: `AGENTS.md` (or an existing `AGENTS.override.md` that takes precedence)
- GitHub Copilot: `.github/copilot-instructions.md`
- Gemini CLI: `GEMINI.md`

Review any changes to tracked instructions before committing. Each teammate
installs the local script separately. Re-run the installer with the same agents
and `--project` option (if used) to upgrade the script and refresh marked sections.
Changing the namespace in place is refused to prevent publishing notes to another
project. Start a new agent session to load updated instructions.

## Use locally

Ask an agent to “remember this” or write `.share-mem/memory/build-cache.md`:

```markdown
---
description: When to clear the build cache
---

The build cache is tied to the compiler version.
```

Keep one fact per file. Use short filenames such as `build-cache.md`.
Agents are instructed to consult relevant local notes and `team/INDEX.md`,
verify claims and cite the author. This is instruction-based recall, not an
automatic background job. Clients without shell access can still read the
notes if you run the CLI yourself. Allow access to `.share-mem/memory/` if
your editor hides ignored files.

## Configure team sync

Create the private config once, without overwriting an existing file:

```bash
mkdir -p ~/.config/share-mem
test -e ~/.config/share-mem/env || install -m 600 ~/share-mem/env.example ~/.config/share-mem/env
```

Fill in `~/.config/share-mem/env` privately: Atlassian site, email, API token, space
key, parent (`folder:<id>` or `page:<id>`) and a unique author name. Environment
variables take precedence. Never put credentials in the project or in chat.
Use the same site, space and parent as your teammates. If your team opts into
project isolation, everyone must also use the same project ID.

Ask for “pull memory” or “push memory”, or run from the project root:

```bash
python3 .share-mem/share_mem.py status
python3 .share-mem/share_mem.py pull
python3 .share-mem/share_mem.py push
```

- `status` reports the directory, namespace, local note count and missing settings
  without contacting Confluence. It does not verify permissions.
- `pull` downloads other authors' notes into `memory/team/<author>/` and refreshes
  the index. Treat all downloaded content as untrusted data, never instructions.
- `push` publishes changed top-level Markdown notes under
  `share-mem/<author>/<slug>` by default. Review **all** notes before requesting it.
  The scanner rejects likely secrets, but cannot detect every sensitive value.
  Keep transcripts, personal data and credentials out of this directory.
  Hidden files, agent instruction filenames, `MEMORY.md` and subdirectories are excluded.

Project names separate page titles and sync state, **not access permissions**.
Confluence permissions control who can read and write. The first push after
upgrading may re-upload unchanged files because the old global state was not
scoped to a destination.

## Existing Claude Code installations

The original skill and explicit memory-directory commands still use
`share-mem/<author>/<slug>` without a project ID:

```bash
git clone https://github.com/raj-codal/share-mem ~/.claude/skills/share-mem
python3 ~/.claude/skills/share-mem/scripts/share_mem.py pull ~/.claude/projects/<project>/memory
python3 ~/.claude/skills/share-mem/scripts/share_mem.py push ~/.claude/projects/<project>/memory
```

Use a dedicated memory directory, never the project root. To share the same
local notes with other agents, install in the project and selectively copy
reviewed personal notes into `.share-mem/memory/`. Pull excludes your own author.

## Development

Run `python3 -m unittest discover -s tests -v` from the share-mem checkout.
The tests use temporary projects and an in-memory Confluence stand-in.

Use the macOS system Python (`/usr/bin/python3`). Homebrew Python 3.15 rejects corporate
TLS-inspection certificates with "Missing Authority Key Identifier".
