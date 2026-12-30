# Workspaces

Setting up a workspace takes a few commands, one config file, and one key file.
When you finish, every OpenRouter call bills the account you chose, and each teammate role runs the model you picked for it.

A workspace is one OpenRouter account and its settings.
It sets which key every call bills to, plus optional models and env.
`default` always exists.

## Commands

```bash
compose workspace                         # list (* = active, keys as their last 4 characters) and the active models
compose workspace personal                # switch; run and verify print `workspace <name>` first
pbpaste | compose workspace add client-x  # create one with the key on the clipboard
pbpaste | compose workspace key client-x  # set or rotate its key; add --linear for its Linear key
pbpaste | compose workspace key client-x --provider lmstudio  # the key of a local provider, see Local models
compose workspace connect client-x              # sign in to OpenRouter in the browser, instead of pasting a key
compose workspace connect client-x --linear     # sign in to Linear in the browser, instead of a key
compose workspace disconnect client-x --linear  # end that sign-in, or remove the Linear key
compose workspace disconnect client-x           # remove its OpenRouter key
compose workspace remove client-x         # delete; removing the active one switches to default
```

From Claude Code, run `/compose:workspace`, `/compose:workspace personal`, or `/compose:workspace add client-x`.
The slash command never asks for a key in chat.
Type `! pbpaste | compose workspace key <name>` instead.

- Keys come from piped stdin or a hidden prompt, and never from an argument.
  They are stored in `~/.compose/auth.json`, not in the config.
- A workspace added without a key stops every command while it is active, so nothing bills another account.
- `disconnect` acts only on what the named workspace itself holds.
  Without a key of its own, the workspace uses `default`'s from then on, and the command says so.
- Names are letters, digits, `-`, and `_`.
  The names `add`, `key`, `remove`, `connect`, `disconnect`, and `default` are reserved.

## Keys

`~/.compose/auth.json` holds every key, at mode 600 in a directory of mode 700.
Its shape is `{"workspaces": {"default": {"openrouter": ..., "linear": ..., "provider:<name>": ...}, "<name>": {...}}}`.
A workspace without its own OpenRouter key bills `default`'s, unless it was added with an empty key.
Jev runs through OpenRouter, so its calls bill to the active workspace's OpenRouter key too; there is no separate TypeSafe key.
A Linear sign-in is stored beside them, under `"oauth"`, by workspace, and so is the note that an OpenRouter key came from a sign-in.
A `typesafe` entry an older `auth.json` still holds is never read, and you can delete it.
The first `compose` command after an upgrade moves any key still in `config.json` or `~/.compose/.env` into `auth.json` and prints one line per key.
Keys reach pi and jev through the environment, and OpenCode through a key file `compose` writes from `auth.json`, never through a command line.

### Signing in to OpenRouter instead of pasting a key

`compose workspace connect <name>` opens OpenRouter's page in the browser and waits up to ten minutes for your answer.
The page may name the app that asks as `127.0.0.1` with a port, not as Compose: that is the compose on this Mac.
When you allow it, OpenRouter makes a new key, named `Compose (<name>)` unless you change that on the page, and compose stores it where a pasted key goes.
From then on it works as a pasted key does, and `compose workspace` lists it as `signed in`.

- The key takes the place of the one the workspace held, once it is saved: until then the old one stays.
- compose sets no spending limit and no end date for the key; you can set both at OpenRouter.
- Pasting a key replaces the sign-in, and signing in again replaces the key.
  The key a sign-in made before stays alive at OpenRouter until you delete it there, and compose says so.
- `compose workspace disconnect <name>` removes the key here only, and so does `compose workspace remove <name>`.
  OpenRouter does not let a key delete itself, so delete it at [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys); compose reminds you of that.
- Ctrl-C stops the sign-in and changes nothing here.
  When OpenRouter had already made the key, compose says so, and you delete it on the same page.
- On a machine with no browser, paste a key.

## Config

The commands edit `~/.compose/config.json` (mode 600), which holds no keys.
[config.md](config.md) lists every key in it.
`~/.compose/repos.json` holds a map per workspace, `{"<workspace>": {"<owner>/<name>": "<main checkout path>"}}`: where each repo of a Linear project is checked out on this machine.
The active workspace is merged over the top level:

```json
{
  "workspace": "work",
  "models": {
    "implementer": "pi:openrouter-fast/z-ai/glm-5.3-flash@preset/glm-5-3-flash-fast",
    "fallback": null,
    "fallback_after": 2,
    "test_reader": "claude:claude-haiku-5-5",
    "fix": "<default: claude:claude-opus-5-5>",
    "crew": {
      "planner": {
        "model": "pi:openai/gpt-6-astra",
        "effort": "high",
        "fallback": [
          { "model": "claude:claude-opus-5-5", "effort": "high" }
        ]
      },
      "default": "claude:claude-sonnet-5-5",
      "small": "claude:claude-haiku-5-5"
    }
  },
  "env": {
    "SOME_VAR": "<any env var the CLI and its tools read>"
  },
  "parallel": 20,
  "claude_parallel": 3,
  "branch_prefix": "compose/",
  "max_stack_prs": 10,
  "workspaces": {
    "work": {},
    "personal": {
      "models": {
        "implementer": "pi:openrouter-fast/z-ai/glm-5.3-flash@preset/glm-5-3-flash-fast"
      }
    }
  }
}
```

The workspace key reaches pi, OpenCode, an OpenRouter review model, and jev, so every OpenRouter call bills that account.
OpenRouter presets belong to an account, so create `glm-5-3-flash-fast` in each workspace's account.
`run` and `resume` send each model one tiny prompt first.
If an id or preset is wrong, the run stops with the provider's message.

`fallback_after` is how many failed attempts a task gets on its own model before `fallback` takes over.
A rate limit, or a provider too busy to start the turn (a 429 or a 5xx before any token), switches at once.
`test_reader` reads each failed test run and writes the implementer's fix brief.
It takes a `claude:`, `codex:` or `grok:` model and runs headless with read-only tools.
A `claude:` reader bills to the Claude Code subscription, never an API key or OpenRouter: every headless Claude call the CLI makes drops `ANTHROPIC_*` (key, auth token, base URL, model overrides) from its environment.
A `codex:` reader bills to the ChatGPT subscription, booked at `$0`.
A `grok:` reader bills to the Grok account it is signed in to, booked at `$0`.
`null` sends the raw test output alone.
It is not probed first: when it fails, the raw output goes back instead.

A model id names its harness:

| Id | Runs |
|---|---|
| `pi:<provider/model>` | pi |
| `claude:<model-id>` | Claude Code with that model |
| `claude` | Claude Code with its default model |
| `codex:<model>` | Codex with that model, see [harnesses.md](harnesses.md) |
| `codex` | Codex with its default model |
| `grok:<model>` | Grok with that model, see [harnesses.md](harnesses.md) |
| `grok` | Grok with its default model |
| anything else | OpenCode |

A Claude implementer and the test reader start lean, with `--safe-mode --strict-mcp-config`: no user CLAUDE.md, skills, plugins, hooks, or MCP servers, about 8K input tokens a turn instead of about 200K.
That flag drops the repo's own `CLAUDE.md`, `.claude/CLAUDE.md`, and `AGENTS.md` too, so the CLI puts them back in the system prompt; `@` imports inside them are not followed.

## Parallel

`parallel` is how many agents start at once.
Set it at the top level, or in one workspace to override it there.

| Command | Uses |
|---|---|
| `run` | `--parallel`, else `parallel`, else 3; Claude Code tasks also stop at `claude_parallel` |
| `resume` | `--parallel`, else `parallel`, else the halted run's value; Claude Code tasks also stop at `claude_parallel` |
| `testcrews` | `parallel` when set, else every writer at once; Claude Code writers also stop at `claude_parallel` |
| `verify` | `--parallel`, else `verify_parallel` in `verify.json`, else `verify_parallel` here, else `parallel`, else 6; Claude Code fixers also stop at `claude_parallel` |

`testcrews` prints the tasks past the cap, with the command that starts them.

`claude_parallel` (default 3) is a second cap, for Claude Code sessions only: `run` and `resume` start at most that many Claude Code tasks at once, and `testcrews` at most that many Claude Code test writers.
It exists because parallel Claude writers can make the machine crawl; pi and OpenCode tasks do not count against it and fill the remaining `parallel` slots.
A Claude task that waits for a slot says so once, and starts as soon as another Claude task ends.
Set it at the top level, or in one workspace, like `parallel`; a value that is not a whole number of 1 or more stops every command.
A task that only falls back to Claude mid-run, after its pi model failed, is not counted.
`designcrews` never reads `parallel`: it starts `--max`, else `design_concurrency` in verify.json, else 3 builders, to stay under Figma's per-minute write rate limit.
A value that is not a whole number of 1 or more stops every command.

## Branch names and stack size

`branch_prefix` (default `compose/`) starts every new project's branch.
`init` reads it once and stores the full branch in the project's verify.json `branch`.
An empty string gives branches named after the slug alone.
Task, test and layer branches are that branch plus `-NNN`, `-tests-NNN`, `-layer-NN`.
`max_stack_prs` (default 10) caps how many PRs one stack opens.
The same key in a project's verify.json overrides it.
Past it adjacent layers fold.
Both can be set at the top level or in one workspace, like `parallel`.

## Linear key

A workspace's Linear key (`compose workspace key <name> --linear`) is required: every `compose linear` command and the CLI's own Linear writes use it, and compose uses no Linear MCP.
The plugin's `compose guard` hook enforces that in every Claude Code session on the machine, the engineering manager's and a plain session in a repo included: with a Linear key or sign-in in the active workspace, a call to any Linear MCP tool (the claude.ai connector, `mcp__linear__*`) is denied, and the reason names the `compose linear` command that does the same.
Without either the hook allows the tool, so a machine where compose is not connected to Linear keeps its connector.
A sign-in that has ended still holds the connector back, since the connector has an account of its own, which may be in another Linear.
Set `COMPOSE_ALLOW_LINEAR_MCP=1` in the environment of a session that must use the connector for something `compose linear` cannot do.
A session gets a workspace's data from `compose linear` with these verbs: `get`, `list`, `create`, `update`, `comment`, `cancel`, `labels`, `project`, `doc`, and for what the connector also served `whoami`, `users`, `teams`, `states`, `projects`, `attachments`, `download`, `assign` and `delete-comment` ([cli.md](cli.md)).
It lets the CLI keep Linear's states true.
It moves tasks to In Progress and In Review, rolls up the stories and the feature, and moves the feature to In Review on verify PASS.
Without the key, `compose doctor` fails and `compose linear` stops with the line that stores one.
A Linear error never stops a run.

### Signing in to Linear instead of a key

`compose workspace connect <name> --linear` opens Linear's page in the browser, waits up to ten minutes for your answer, and prints the Linear workspace, the person it connected and the teams it can see, five at most by name.
Allow both reading and writing: with reading only, nothing is saved.
Changes compose makes in Linear then appear as that person.
compose registers itself with Linear, so there is no application to set up.
Update every compose on the Mac before you connect the first time: an older one does not know sign-ins, and would use the `default` workspace's key in their place.

- A workspace has a key or a sign-in, never both: each replaces the other, once the new one is saved.
- compose renews the sign-in by itself, and a command that began with a sign-in uses a renewed or a new one at its next call.
- A command that began with a key keeps that key to its end; a sign-in made meanwhile counts from the next command.
- A command that began with a sign-in stops at its next call when a key was stored in its place meanwhile, and says to run it again.
- When the sign-in ends while a command runs, because it was withdrawn in Linear for example, each Linear step of that command fails and says to sign in again.
  Once you have, the command's next step uses the new sign-in.
- A command that starts after the sign-in has ended works as it does without a key, and says to sign in again; only the connector stays held back.
- compose never uses the `default` workspace's connection in place of a sign-in that has ended.
  A command that is running stays with the workspace whose connection it began with, also after `disconnect`; a command started after `disconnect` uses `default`'s.
- compose keeps the tickets of a project it read through a sign-in in `~/.compose/linear-issues`, readable by you alone, and asks Linear only for what changed.
  A ticket that was deleted or taken out of a project may stay in `compose prd` and `compose ground` for up to 10 minutes, and so may a ticket that just got its label be missing from the delivery plan and the factory.
  `compose linear list`, `compose reconcile list` and `compose reconcile check` always show what Linear has now.
  Linear's server takes 0.3 to 2 seconds for each request, so the first read of a project with 200 tickets takes up to a minute, and the next ones a few seconds at most.
- `compose workspace disconnect <name> --linear` deletes the sign-in here first, then tells Linear, and so does `compose workspace remove <name>`.
- On a machine with no browser, use a key.

### A key or a sign-in

Both ways connect a workspace to Linear, and both stay supported.

- A key, `compose workspace key <name> --linear`, is asked with Linear's ordinary API.
- A sign-in, `compose workspace connect <name> --linear`, is asked with Linear's own server for agents.

A workspace uses one of them at a time, the one you chose last.
compose never changes it by itself: a refused key stays a refused key, and a sign-in that has ended waits until you sign in again or store a key.

The commands are the same either way, but a sign-in cannot do all of what a key can:

- It cannot create the Planning state: add a state named "Planning" to the team in Linear's settings, and compose uses it.
- It cannot delete a comment by its id: delete it in Linear.
- It keeps one relation between two tickets, so a new blocker takes the place of a plain "related", which compose says; two tickets that are marked as duplicates stay so, and compose refuses to make one block the other.
  The "related" does not come back when the blocker is taken off.
- A ticket that is merged into another one stays in Linear's Duplicate state.
- It writes over a text only when that is still the text compose read, and when Linear shows where the text ends.
  Otherwise nothing is written, and compose says whether to repeat the edit or to make it in Linear.
- It cannot save a picture exactly as it was uploaded: open it in Linear to save the original.
- A search finds tickets by the words in their title and text, and documents (`compose linear doc search`) by the words in their title only.

#### When Linear changes its tools

Linear can change the tools of its server for agents at any time, and compose has to match them.
For a workspace that is signed in, compose looks at Linear's list of tools with the first command that uses Linear after the sign-in, with the first one of each day, and when Linear refuses a request in a way that points to such a change.
When something compose uses is no longer there, it says:

```text
Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile.
```

Only the commands that need what was changed stop, before they send what was changed, and everything else goes on.
Run `compose update`, or store a key until there is an update.
While the message stands, the list is looked at again after 10 minutes, with the next command that uses Linear, and the message goes away by itself when nothing is wrong any more.
A look takes 5 seconds at most, and one that fails changes nothing and is tried again after 10 minutes.
`compose doctor` gives it up to 20 seconds, and looks even when a command's look has just failed.
An update of compose starts without the message.
`compose doctor` prints it as a `WARNING` line, and `compose doctor --json` gives it as `accounts.linear.problem`, which is null otherwise.
What the last look found is kept in `~/.compose/linear-tools-<name>.json`.
A workspace with a key never looks and never has this message.

## Linear state names

compose reads and moves Linear issues by six state names: Backlog, Todo, Planning, In Progress, In Review and Done.
A team that names its states another way is described once, in the workspace that holds its Linear key:

```json
"workspaces": {
  "jobscan": {
    "linear_states": {
      "Todo": "Ready for Dev",
      "In Progress": "Dev In Progress",
      "In Review": "PR In Review",
      "Done": "Staged"
    }
  }
}
```

Each key is compose's state and each value is the team's name for it.
With this table a dispatched task moves to Dev In Progress, a passed one to PR In Review, and `compose clean` moves merged work to Staged.
The lines compose prints on a move name the state as the board shows it.
Everything else in compose, its docs and its agents keeps saying Todo, In Progress, In Review and Done, and `compose linear` prints and takes those names; `--state` takes the team's name too.

A value may be a list of names.
compose moves an issue to the first name in the list that the team has, and reads every name in the list as that state.
`"Done": ["Done", "Staged"]` reads a Staged issue as finished and still moves merged work to Done.

- A state of the team's own that already carries compose's name is read by it with no entry: with `"Done": "Staged"`, an issue a person moved on to Done is finished, and compose leaves it there.
- A state no entry names keeps its own name, and compose never moves an issue to it.
- A canceled state needs no entry: compose knows it by its type, whatever it is called.
- A team in the same workspace that has compose's own names is read and moved as before.
- Planning is found by name, and made when the team has none; name the team's own planning state under `"Planning"` to use that one.
- An issue goes to Planning when `compose planner` starts on it, and to Todo (here Ready for Dev) when that planner reports `done`.
- `compose workspace` lists the active workspace's table.


## Skip QA

Manual QA is a person who is not technical testing the app as a user would.
Work that gives them nothing to see or try carries the team's Skip QA label, when the team keeps one: compose never makes the label.
compose adds it by itself to every compose task, and to every issue with one of the workspace's `always` labels.
The planner adds it to a story that has nothing a user can see or try, such as backend only, infra or tooling work.
An issue made before the team kept the label gets it the next time compose reads it.

The label and the `always` list are set per workspace:

```json
"workspaces": {
  "jobscan": {
    "linear_skip_qa": {
      "label": "Skip QA",
      "always": ["Type > Tech Task", "Type > Design Task"]
    }
  }
}
```

Both keys are optional: the label defaults to `Skip QA`, and `always` to `["Task"]`.
A list replaces the default, so name `Task` in it when a standalone Task label still means a task.
A bare name (`Design Task`) matches that label standalone or as any group's child, and `Type > Tech Task` matches only the `Type` group's child.
The label the repo's types map in `.compose/linear.json` writes a task as counts as an `always` label too.

## Crew models

`models.crew` picks each teammate's model by role, then `default`.

- An entry is a model id, or `{"model": ..., "effort": "high"}`.
  The second form sets Claude Code's `--effort`, or pi's `--thinking` for a `pi:` model.
- An entry may carry a `fallback`, which is another entry or an ordered list.
- `crew start` probes the model it would start on, then each fallback in turn, once a day each.
  It takes the first one that answers and prints which one and why.
  When none answers, it stops before opening a tab and names each model with the error its probe got.
- The team lead's model is the `orchestrator` entry, else `default`.
  It delegates, so it never uses `planner`.
  The architect, which runs only for a change of course, uses `planner` when it has no entry.
  Groundwork and test-writing teammates use `groundwork`.
  The designer uses `designer`, Opus 5.5 at high effort when the entry is missing, and the hand test's QA uses `handtest-qa` the same way.
  Builders and `design-review` use `design`, else `default`.
  A role with no entry falls to the entry named by its first word (`design-003` to `design`).
- `crew start --model small` overrides the role.
  The value can be any name under `models.crew`, or a `claude:<model-id>`.

Teammate sessions run in Claude Code, pi or a harness from [harnesses.md](harnesses.md), so an OpenCode id under `models.crew` stops `crew start`.
A pi teammate session loads this repo as its skill but not Claude Code's plugin hooks, so the team lead's edit guard does not apply to it.

## Local models

A server that speaks the OpenAI chat API, such as Ollama, LM Studio, or vLLM, can run a model with no OpenRouter call and no cost.
Declare it under a top-level `providers` map in `~/.compose/config.json`, by name:

```json
{
  "providers": {
    "ollama": {
      "base_url": "http://localhost:11434/v1",
      "models": ["qwen3-coder:30b"]
    }
  },
  "models": {
    "implementer": "pi:ollama/qwen3-coder:30b"
  },
  "workspaces": {
    "lab": {
      "providers": {
        "ollama": {
          "base_url": "http://gpu-box:11434/v1"
        }
      }
    }
  }
}
```

- `base_url` is required and starts with `http://` or `https://`.
- `models` is optional.
  When it is set, a model of that provider that is not in the list stops every command with a line that names the list.
  When it is not set, any model id is accepted.
- A name is lowercase letters, digits, `-`, and `_`.
  `openrouter` and `openrouter-fast` are reserved.
- A workspace's `providers` entry replaces the top-level entry of the same name as a whole, so give it its own `base_url` and `models`.
  Providers it does not name stay as they are.
- A bad entry stops every command with a line that names the entry.

`pi:<provider>/<model>` runs in pi, and a bare `<provider>/<model>` runs in OpenCode.
Any role can name one: `models.implementer`, `fallback`, `fix`, and every `models.crew` entry (teammate sessions run in pi, so those use the `pi:` form).
A `pi:` model goes to pi through `~/.compose/pi-providers.js`, which `compose` writes from the `providers` map and rewrites when it changes.

A server that needs a key gets one per workspace:

```bash
pbpaste | compose workspace key client-x --provider ollama
```

The key comes from piped stdin or a hidden prompt, like the other key commands.
The provider must be declared first, at the top level or in that workspace.
The key goes into `auth.json` as `provider:<name>`.
A workspace without its own key for a provider uses `default`'s.
Every command exports it as `<NAME>_API_KEY`, with the name in capitals and every other character as `_` (`lm-studio` gives `LM_STUDIO_API_KEY`).
pi reads it from that variable, and OpenCode from a 0600 file `~/.compose/<name>.key` that `compose` writes.
`compose workspace remove` deletes that file when it holds the removed workspace's key.
The reach check sends it as a bearer token.
A server with no key needs no key command, and the reach check sends no `Authorization` header.

Before a probe or a run, each local provider it will call must answer `GET <base_url>/models` within 5 seconds.
Any HTTP answer counts, even an error status, since it shows the server is up.
When it does not answer, nothing is probed, cloned, or run, and the line says:

```text
local provider ollama at http://localhost:11434/v1 is not answering: start the server, then run again
```

`run` and `resume` put `preflight stopped; nothing was cloned or run.` in front of it.
`compose doctor` shows one row per declared provider, `local provider <name>`, with the fix `start the server at <base_url>`.

A local call costs `$0.0000`.
It appears in the cost line as a priced row under the provider's name, with its calls and tokens, for example `ollama $0.0000 (3 calls, 5120in/310out)`.

## Billing halts

Any provider can answer "payment required".
That includes OpenRouter (with every Jev call), Cerebras or Groq through OpenCode, and jev's own calls.
When one does, `run` and `verify` halt, and three things follow:

- No attempt is consumed and nothing is retried.
- Running tasks finish and no new task starts.
- The banner names the provider, quotes its message, and prints the top-up link and the exact resume command.
  The exit code is 3.

After topping up, run `compose resume --project <name>`.
Passed tasks keep their branches.
A halted verify reruns from its first stage.
`COMPOSE_FAKE_402=openrouter` simulates a halt for testing.

`run` and `resume` try not to reach a halt in the first place.
When a task runs on an OpenRouter model, they ask OpenRouter how much credit the key has left before anything is cloned.
They stop when that is less than the dearest `parallel` tasks are estimated to cost, with the numbers and the top-up link.
A task is estimated at the mean cost of that model's latest 20 finished tasks in the repo, else $0.25.
A key with no limit, a key that cannot be checked, and `--force` all start the run without a verdict.
