# Harnesses

A harness is the agent CLI a session runs in.
Compose runs its agents in Claude Code, in pi, in OpenCode, in Codex, and in Grok.
This page says how a model id picks the harness, which harnesses exist, and which role runs in which.

- [What a harness is](#what-a-harness-is)
- [The prefix rule](#the-prefix-rule)
- [The harness table](#the-harness-table)
- [Which roles run where](#which-roles-run-where)
- [Models per harness](#models-per-harness)
- [Safety](#safety)
- [How to add a row](#how-to-add-a-row)
- [What is not covered yet](#what-is-not-covered-yet)

## What a harness is

Every agent in compose is a session in some agent CLI, and that CLI is its harness.
The model id you give a role picks the harness, so there is no separate setting for it.
The engineering manager runs in whichever CLI you started it in, and everything it starts runs in the harness its own model id names.

## The prefix rule

The start of a model id names the harness.

| Id | Harness | Runs |
|---|---|---|
| `claude:<model-id>` | Claude Code | that model |
| `claude` | Claude Code | its default model |
| `pi:<provider/model>` | pi | that provider's model |
| `codex:<model>` | Codex | that model |
| `codex` | Codex | its default model |
| `grok:<model>` | Grok | that model |
| `grok` | Grok | its default model |
| anything else | OpenCode | that model id, for implementers only |

- `claude:`, `pi:` and each row key of the [harness table](#the-harness-table) (`codex:<model>` and `grok:<model>`, and bare `codex` and `grok`) name a harness.
- `codex`, `gemini` and `grok` are reserved: none of them can be a provider name under `providers` in the config, and a config that names one stops with a line saying so.
- Any other id is an OpenCode model id.
  OpenCode runs implementers, fallbacks and fix rounds only, never a teammate or a team lead.
- `gemini:` is not a harness id yet, see [What is not covered yet](#what-is-not-covered-yet).

## The harness table

`HARNESSES` in `bin/fc_harness.py` is the one table of harnesses beyond Claude Code and pi.
Every other module reads it through the accessors in that file, so nothing else names a harness.
A row is non-empty only when the harness is supported, and the row keys are the ids that start with it.

| Row key | What it holds |
|---|---|
| `codex` | Codex: the `codex` executable, its home (`CODEX_HOME`, else `~/.codex`), the `$` that starts its skill (`$compose`), the command that probes a model, the command that runs one headless turn, the `codex login status` check, and the hooks `compose setup` installs for it |
| `pi` | pi as the engineering manager's CLI, a native row: the `pi` executable, its home (`PI_CODING_AGENT_DIR`, else `~/.pi/agent`) and the `/skill:` that starts its skill (`/skill:compose`). It has no session variable and no hooks, and it is not a crew harness: `crew_rows()` leaves it out, so `pi:<provider/model>` ids keep their own code path, and `RESERVED` leaves it out too |
| `gemini` | reserved, with no row yet |
| `grok` | Grok: the `grok` executable, its home (`GROK_HOME`, else `~/.grok`), the `/` that starts its skill (`/compose`), the command that probes a model, the command that runs one headless turn, the `grok models` sign-in check, the variables compose sets for it, and the 12 seconds compose waits before its first prompt. It has no hooks |

The reserved names are exactly the keys of this table, so a new key reserves its name the moment it is added.

## Which roles run where

| Role | Runs in | Where it is decided |
|---|---|---|
| Engineering manager | the CLI you started it in: `claude` then `/compose`, `codex` then `$compose`, `grok` then `/compose`, or `pi` then `/skill:compose` | `compose setup` prints the next line |
| Team lead | Claude Code, pi, Codex or Grok | `crew start`, through `models.crew` |
| Teammates (every other `crew start` session) | Claude Code, pi, Codex or Grok | `crew start`, through `models.crew` |
| Implementer, fallback, fix | Claude Code, pi, OpenCode, Codex or Grok | `models.implementer`, `models.fallback`, `models.fix`, each with an optional effort, see [Implementer effort](config.md#implementer-effort) |
| `test_reader` | Claude Code, Codex or Grok | `models.test_reader` |

- The engineering manager is not started by compose.
  When Claude Code is not installed and another harness is set up, the last line of `compose setup` inside herdr is `next: run codex in a pane and type $compose`, or with Grok set up and no Codex, `next: run grok in a pane and type /compose`.
  With only pi set up, it is `next: run pi in a pane and type /skill:compose`.
  Otherwise it is `next: run claude in a pane and type /compose`, and outside herdr it is `next: run compose to open herdr` either way.
- Teammates and the team lead run in Claude Code, pi, Codex or Grok.
  `crew start` stops on any other id, naming the four harnesses and ending with `OpenCode ids are for implementers only`.
- A Codex teammate needs a signed-in Codex.
  `crew start` checks `codex login status` first, and never signs in for you.
- A Grok teammate needs a signed-in Grok.
  `crew start` reads `grok models` first, and never signs in for you.
  compose then waits 12 seconds before the first prompt, because another tool measured an old Grok losing text typed earlier.
- An implementer, a fallback and a fix round on a `codex` id run through `codex exec`, headless and without a session, in the task's clone.
  On a `grok` id they run the same way, through `grok -p`.
- `test_reader` runs the same way with a read-only sandbox (on a `grok` id, with each tool that writes denied), so the reader can point at a file and line but never edit or run anything.
  It takes a `claude:`, a `codex` or a `grok` id, and an id that names neither turns the reader off.

- A pi engineering manager has no hooks: pi has no `hooks.json`, so `guard`, `skillcheck` and `reenter` do not run in it, as in a pi teammate.
  `compose setup` links the skill to `<pi home>/skills/compose` and copies each command as `compose-<name>/SKILL.md`, so `/skill:compose-away` and the others work.
  A pi session sets no variable compose reads, so it takes the top-level models; name `COMPOSE_HARNESS` and a `harnesses` block to give it others.

## Models per harness

Which model each role gets under a harness comes from that harness's `harnesses.<name>` block in `~/.compose/config.json`.
The block is merged over the top level, one level deep, so it only names what differs.
The session's harness is the `crew start --harness <name>` flag.
Without the flag it is `COMPOSE_HARNESS`.
Without that it is the harness whose own session variable is set, which for Codex is `CODEX_THREAD_ID` and for Grok is `GROK_SESSION_ID`, so a session started by hand in Codex picks the `codex` block with no flag, and one in Grok the `grok` block.
That Grok sets its variable in the shell where `compose` runs has not been seen; if it does not, set `COMPOSE_HARNESS=grok`.
That check comes before `CLAUDECODE`, because a Codex started from a Claude Code shell still carries `CLAUDECODE=1`.
So a Claude Code session started from inside a Grok shell reads as a Grok session, as it reads as a Codex session from inside a Codex shell; `COMPOSE_HARNESS=claude` or `crew start --harness claude` overrides it.
With none of them it is `claude` under Claude Code (`CLAUDECODE=1`), and `claude` has no block.
A harness with a built-in default needs no block in `~/.compose/config.json`.
Codex has one, made from the top level: every role on `claude` or a `claude:<id>` model runs on `codex`, Codex's own default model, and a role on any other model keeps it.
Grok has one made the same way, with `grok` in place of `codex`.
A `harnesses.codex` or `harnesses.grok` block replaces that default whole.
compose never writes the block or any other part of the config.
A block whose `models.crew` has no `default` stops with a line saying so.
A harness other than `claude` with no built-in default and no block stops with a line naming it, which is only `gemini` today.
In a Codex or Grok session with no block, every `models.tiers` entry on a `claude` or `claude:<id>` model, the default lists included, also runs on `codex` (in Grok, on `grok`) with its effort kept, and that harness's block still replaces the default whole.

A block with no `designer` entry still gets the built-in designer default, `claude:claude-opus-5-5`, which needs Claude Code.

The block, its keys and what a bad entry does are in [config.md](config.md), so this page does not repeat them.

## Safety

A harness session runs tools on this machine, so this section is the page's safety half: what a session may do, and what compose never does.
The fences live in `bin/fc_harness.py`: `_codex_argv` and `_grok_argv` for a crew session, and `_codex_once` and `_grok_once` for a one-shot turn.

- How teammates run follows the level in the [access record](config.md#the-access-record), one choice per Mac: `full`, `checked`, or none while the person has picked nothing.
- With `full`, a Claude teammate runs with `--permission-mode bypassPermissions` and Claude Code's warning about that mode skipped, so no safety check looks at what it does; `permissions.deny` still keeps its role's MCP servers out.
- With `checked` or none, a Claude teammate runs in Claude Code's auto mode, whose safety check refuses what looks dangerous.
- After 3 refusals in a row or 20 in all, Claude Code used to go back to asking, and the teammate stopped there.
- It is now refused instead and the work goes on, and a turn ends by itself after 20 refusals in a row.
- An `ask` rule in the person's or the repo's Claude Code settings is refused for a teammate too, so what teammates need there is an `allow` rule.
- The servers in a repo's `.mcp.json` are approved for teammates, except one the person rejected.

- With `full`, a Codex teammate or team lead runs with `--dangerously-bypass-approvals-and-sandbox` in place of `-s workspace-write -a never` and the network setting: no sandbox and no approval prompt, with the cwd still trusted and the same `--add-dir` folders.
- With `checked` or none, a Codex teammate or a Codex team lead runs in MH-9's fence: `-s workspace-write -a never`, the network on, and the cwd trusted.
- A fenced Codex session may therefore write inside its cwd and every folder the fence adds, and it may use the network; with `-a never` it never waits on an approval prompt.
- Codex's one-shot fence is a departure from MH-9's words the product owner confirmed (NEB-1533, 2026-10-22): the test reader's turn gets `-s read-only`, and every other one-shot turn gets `-s workspace-write` with the network on and `--add-dir` for the git dirs only.

- A Grok teammate runs with `--permission-mode bypassPermissions` and no sandbox: it never waits on an approval, it uses the network, and it may write anywhere your user can, as a pi teammate may.
- Neither Grok nor pi has a safety check, so the level changes nothing for them.
- A pi teammate or implementer in a pane starts with `--no-approve`, so pi never asks to trust the folder: the repo's `.pi` files and `.agents/skills` are ignored, and `AGENTS.md` and `CLAUDE.md` still load.
- The test reader's turn on a `grok` id denies each tool that writes, with `--deny`.
- A Grok session compose starts has none of compose's hooks: `guard`, `skillcheck` and `reenter` do not run in it, as in pi.
- In the sessions it starts, compose sets a variable meant to turn off Grok's reading of Claude Code's hooks.
- In a Grok session you started yourself, compose's own Stop hook returns at once if Grok gives the hook its session id, which has not been seen here.

### What keeps an agent from the access record

- Codex with the safety check: its sandbox.
  No folder compose adds to it is, holds or lies in the record's folder; one that would is left out.
  compose passes `sandbox_workspace_write.writable_roots=[]`, so a repo's `.codex/config.toml` adds no folder either.
  The cost is that writable folders you set in your own `~/.codex/config.toml` do not reach a fenced session.
  A teammate whose own folder would open the record, such as the home folder, does not start.
- Claude Code with the safety check: a deny rule on the record's folder for its own editing tools and the shell writes it recognises, and the safety check for every other command.
  A teammate on an added account keeps its memory and plans in a folder in there, so for it the rule names files instead: every record and its lock, and every file with a dot in its name directly in an account's folder, such as its sign-in.
- pi and Grok: nothing, since they have no check and always run with full access.
- An agent with full access can do anything.
- A one-shot Claude Code turn (an implementer or a fix round) has the same deny rule, for its editing tools and the shell writes it recognises; nothing else holds its shell.
- A one-shot turn through OpenCode or pi has nothing.
- A `HOME` an agent planted does not lift the level: `full` counts only from your account's own home folder.

These are the folders a Codex session with the safety check may write, and why:

| Folder | Who gets it | Why |
|---|---|---|
| its own folder, `/tmp` and `$TMPDIR` | everyone but the test reader | Codex's `workspace-write` always gives them |
| the git dirs of its folder | everyone but the test reader | a commit in a worktree writes in the main checkout's `.git` |
| the project's results folder | teammates and the team lead | briefs, reports and the board are there; when a link leads it outside its repo, the teammate does not start |
| the `--work-repo` worktree and its git dirs | a teammate with a work repo | its work is there |
| `~/.compose` | the team lead | every compose command it runs writes locks, `load.json`, `shed.json`, `history.jsonl`, pins and other state straight into it |
| the treehouse pool | the team lead | compose makes and frees worktrees there |

What still could change the record, or start an agent past its level:

- An agent that has herdr run a command in a pane of its own, which is outside its sandbox.
- compose's other files in `~/.compose`, some of which run outside the sandbox: `env` in `config.json` can name another `PATH` or `CODEX_HOME`, `models` can name a pi or Grok id, which has no safety check, and `~/.compose/src` is compose's own code, where the default install puts it.
- Project files that run outside any sandbox: `.mcp.json` (compose approves its servers for teammates), `.claude/settings.json`, `.codex/config.toml`, the commands in `verify.json`, and tests.
- A hook or a setting written into a checkout's git dirs, which the next git command outside the sandbox runs.

### Hooks, panes and signing in

- For Codex, `compose setup` writes compose's hooks into the harness home's `hooks.json` and their trust records into its `config.toml`, merged into whatever is already there, never replaced.
- Each trust record is keyed by the resolved folder and the file's name, so a symlinked `CODEX_HOME` still matches, and a `hooks.json` that is itself a link is keyed by where the link is, not by where it leads.
- compose never passes `--dangerously-bypass-hook-trust`.

- herdr gives every new pane the row's `home_env` (`CODEX_HOME`, `GROK_HOME`) when the caller has it set, `CLAUDE_CONFIG_DIR` the same way, made absolute, and `PATH`; the pane rules are in [herdr.md](herdr.md).
  Compose reads session logs from `~/.claude/projects` alone, so with `CLAUDE_CONFIG_DIR` set to a folder of your own `compose usage` counts Claude Code teammates as `uncounted`.
  Those on an account added with `compose account` are counted: its `projects` folder is a link to yours.
- Before a Codex `crew start`, it runs the row's read-only sign-in check, `codex login status`, with the pane's home.
- Before a Grok start compose runs `grok models`, which reads the sign-in and starts no agent, and asks once more if the first answer does not say you are logged in, since an expired token is said to be refreshed by the first.
- compose never signs in, and it never presses a key on a sign-in screen it can tell: a failed check exits with `login_message`'s text, which names the `codex login` or `grok login` to run yourself, or says that the program is not installed.
- compose cannot tell Grok's sign-in or trust screen yet, so it types a Grok teammate's brief once, and never presses Enter after it or types it again.
  A Grok not seen to start on its brief within about 20 seconds keeps its tab and is reported `blocked`, so look in the tab.

- compose still starts on Python 3.9, so no module imports `tomllib` at module level.
- `trust_state` in `bin/fc_checks.py` reads the trust file's TOML by trying `import tomllib` inside the function, falling back to a line parser when the Python has no `tomllib` (3.9 does not).

## How to add a row

1. Add a non-empty row to `HARNESSES` in `bin/fc_harness.py`, under its reserved key when it has one.
   A row names the executable, the home variable and its default, the session variable, the sigil that starts the skill, an example model id, the probe, the headless command, the parser of its events, the sign-in check and the hooks.
   Three fields are optional: `env`, the variables its sessions and turns are given; `login_text`, the words a sign-in check that exits 0 either way must print; and `settle`, the seconds `crew start` waits before the first prompt.
2. Nothing else lists harnesses.
   `RESERVED` and `rows()` read the table, and `harness_of`, `crew_argv` and `once_command` choose the row from the model id.
3. Document the row key on this page, in the prefix rule and the table.
   A test reads `RESERVED` and `rows()`, so a row that is not here fails until it is.

## What is not covered yet

- Gemini (NEB-1490) is not supported yet.
  `gemini` is a reserved name with no row, so `gemini:` runs nothing.
- Grok's flags were read from other tools and not run here (2026-12-26).
  The comment above the `GROK_` constants in `bin/fc_harness.py` lists each command to run and what to change.
- Whether a Grok session you started yourself runs compose's Claude Code hooks has not been seen.
- That `GROK_CLAUDE_HOOKS_ENABLED=false`, which compose sets, turns off Grok's reading of Claude Code's hooks has not been seen here.
- That the end of a background command starts Grok's next turn, which is how a Grok manager or team lead hears events, has not been seen here.
- A Grok sign-in with only `XAI_API_KEY` may be refused.
- A used-up Grok balance fails the turn and does not halt the run for payment.
- Outside herdr, bare `compose` prints `opening herdr session compose: run claude in a pane and type /compose`.
  It names only `claude` and `/compose`, also when Codex or Grok is the harness you set up.
