<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/agent-eta-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/agent-eta-logo-light.png">
    <img src="assets/agent-eta-logo-light.png" alt="Agent ETA" width="320">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/jaymay549/Agent-eta/actions/workflows/tests.yml"><img src="https://github.com/jaymay549/Agent-eta/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <a href="https://github.com/jaymay549/Agent-eta/releases/latest"><img src="https://img.shields.io/github/v/release/jaymay549/Agent-eta?label=release" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Claude%20Code-plugin-ff5a2c" alt="Claude Code plugin">
  <img src="https://img.shields.io/badge/Codex-skill-black" alt="Codex skill">
</p>

<h3 align="center">Your coding agent has no idea how long things take.<br>Agent ETA fixes that.</h3>

<p align="center">Ask Claude Code or Codex how long a task will take and it will happily say 90 minutes for something it finishes in 11. Agent ETA times every task through verification and corrects the next quote with your own results.</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/agent-eta-demo-dark.gif">
    <source media="(prefers-color-scheme: light)" srcset="assets/agent-eta-demo-light.gif">
    <img src="assets/agent-eta-demo-light.gif" alt="A coding request in a terminal. Agent ETA quotes it: the ordinary guess is 90 minutes, your history says 8 to 19. A timer runs until the tests pass, and the task is done in 11.4 minutes, inside the range." width="640">
  </picture>
</p>

<p align="center"><b>In the author's log the agent's own guess was off by a median of 79 minutes. After Agent ETA, 8.</b></p>

## Install

**Claude Code** (one command, tracking is on from the first prompt):

```
/plugin install agent-eta --marketplace jaymay549/Agent-eta
```

**Codex** (clone, run setup, start a new session):

```sh
git clone https://github.com/jaymay549/Agent-eta.git ~/.codex/skills/agent-eta
python3 ~/.codex/skills/agent-eta/scripts/pilot.py setup
```

Needs `python3` 3.9+. That's it: standard library, one SQLite file, no account, no network. More options in [Install details](#install-details).

## Does it work?

<p align="center">
  <img src="assets/agent-eta-accuracy.png" alt="Chart of 27 verified coding tasks from the author's log, December 2026, in minutes on a log scale. The ordinary guess runs far above the actual times; the Agent ETA estimate tracks them. Median miss fell from 79 minutes to 8, and from 27 minutes over the first 13 tasks to 4.5 over the last 14.">
</p>

27 verified tasks on Claude Code, December 2026. The agent's ordinary guess ran about 10x too long. Corrected by its own history, the median miss fell from 79 minutes to 8, and from 27 minutes over the first 13 tasks to 4.5 over the last 14. This is one developer's log; your own numbers are what the skill learns from. The chart is regenerated from an `export` of that log by `assets/src`.

## Why it's different

- **It learns from you, not a benchmark.** Your model, your effort setting, your repos, your habits. Every finished task corrects the next quote.
- **It times to "verified", not "the agent said done".** The clock runs until tests pass or the finish line you agreed on is met.
- **It stays on your machine.** Python standard library, one SQLite file in `~/.agent-eta`. Nothing is uploaded. Delete the folder to delete everything.
- **It tells you which method is winning.** A weekly review compares the agent's raw guess, its inspected estimate, your history and the corrected estimate, and writes calibration notes every later quote reads.

## Using it

Once installed, new coding tasks are timed automatically (every task until 20 are on record, then one in 5). You can also ask for it (`/agent-eta` in Claude Code, `$agent-eta` in Codex):

- “Use agent-eta. I have two hours. Estimate this bug fix and then implement it.”
- “Use agent-eta to estimate this change. I only want the estimate.”
- “Use agent-eta to review my last week. Which method worked best?”

### The first weeks

It starts out knowing nothing about your setup, so the first quotes are the agent's own judgment.

- The first estimates run high (the author's were 5 to 14 times the real time). Each finished task corrects the next quote; after about 10, the corrected range usually holds.
- Every new coding task is timed until 20 are on record, then one in 5.
- Run a weekly review (“Use agent-eta to review my last week”). It writes this machine's calibration notes, which every later quote reads. Once a week has passed and 5 tasks have finished since the last review, the agent mentions at the end of a timed task that one is due.
- Say so when you step away from a task, so the agent can pause the clock: the timer cannot tell idle time from work. In the author's log no pause was ever recorded, and the longest outliers were probably idle time.
- Tell the agent your model and effort setting if it cannot see them: without them, runs on different settings are pooled.

## Install details

<p align="center">
  <img src="assets/agent-eta-install.png" alt="Install: Claude Code users install the plugin with one command and the skill and its hook come together; Codex users clone the skill and run setup; everything stays in one SQLite file in ~/.agent-eta.">
</p>

**Claude Code: install the plugin.** It brings the skill and the per-prompt hook together, so there is nothing to set up: tracking is on from the first prompt, and the first session says so in one line. In a Claude Code session (2.1.275 or later):

```
/plugin install agent-eta --marketplace jaymay549/Agent-eta
```

On an older version, run `/plugin marketplace add jaymay549/Agent-eta`, then `/plugin install agent-eta@agent-eta`. Update with `/plugin update agent-eta`; disabling or uninstalling the plugin removes the hook with it. The skill is then named `agent-eta:agent-eta`.

A clone in `~/.claude/skills/agent-eta` works the same way: the folder carries the plugin manifest, so Claude Code loads it as a plugin (`agent-eta@skills-dir`), hook included, with no install step. If you have both, Claude Code loads only the installed plugin and lists the clone as not loaded; delete the clone to avoid confusion.

**Codex: clone the skill and run `setup`,** then start a new session:

```sh
git clone https://github.com/jaymay549/Agent-eta.git ~/.codex/skills/agent-eta
python3 ~/.codex/skills/agent-eta/scripts/pilot.py setup
```

`setup` turns tracking on and tells the agent host to ask the script on every prompt: for Claude Code it adds a hook to `~/.claude/settings.json`, for Codex a marked block in `~/.codex/AGENTS.md`. It keeps every other setting, saves the old file beside it (`*.agent-eta-backup`) before the first change, and running it again changes nothing. `--dry-run` shows what it would change, `--remove` undoes it, and `--first` / `--then-every` set the sampling (next section). One run sets up every supported agent it finds on the machine (Claude Code and Codex today), pointing each at its own installed copy when it has one; `--host claude-code` or `--host codex` limits it to one. It also names the other coding agents it finds but cannot set up yet (Cursor, Gemini CLI, Windsurf), so you know to add the line by hand (Automatic tracking, Other hosts), and prints what to expect in the first weeks. When Agent ETA is also installed as a Claude Code plugin, `setup` leaves Claude Code to the plugin's hook and removes an older one from `settings.json`, so the reminder never arrives twice. Without the plugin or `setup` the skill still works, but only on the tasks you ask it to time; the first time it quotes a task with tracking off, the agent offers `setup` once.

Both can be installed at once: they share one history file, and a quote records which host and model it was made on. Update with `git pull` in that folder.

Use it on consecutive coding tasks, including the awkward ones.

The skill checks `open` first and continues a matching pending, running or paused task, so the same work is never quoted twice. Otherwise it records a quote before starting the clock. It tracks a focused session through verification and separately reports elapsed wall time. The week command compares tasks started within the previous seven days, as of the moment it is run; `week --days N` widens it, and each task row carries its project, category and shape so a new quote can be sized against logged work and reuse the same project nickname. The skill runs when invoked, or by itself once automatic tracking is on (next section). You can also use its CLI directly, from any repo:

```sh
python3 ~/.claude/skills/agent-eta/scripts/pilot.py open
python3 ~/.claude/skills/agent-eta/scripts/pilot.py week
```

The commands in this README use the clone's path. With the plugin, the script lives in Claude Code's plugin cache under a folder named for the version, so the simplest way is to ask the agent ("show my Agent ETA week"); to run it yourself, find it with `ls ~/.claude/plugins/cache/agent-eta/agent-eta/*/scripts/pilot.py`.

## Automatic tracking

The skill only records the tasks it is invoked for, and people forget. In the author's log nothing was recorded for two weeks while work shipped. Automatic tracking fixes that: every new coding task is timed until 20 verified tasks can feed the correction, then one task in 5, picked by the script before the task is seen so that the sample does not lean toward big or memorable work.

```sh
python3 ~/.claude/skills/agent-eta/scripts/pilot.py autotrack on                        # defaults: 20, then 1 in 5
python3 ~/.claude/skills/agent-eta/scripts/pilot.py autotrack on --first 10 --then-every 3
python3 ~/.claude/skills/agent-eta/scripts/pilot.py autotrack                           # show the state
python3 ~/.claude/skills/agent-eta/scripts/pilot.py autotrack off
```

A skill cannot switch itself on, so the agent host has to be told once to ask the script on each prompt. `pilot.py setup` (see Install) does that and turns tracking on. The rest of this section is what it writes, for doing it by hand or for a host it does not know.

**Claude Code.** `setup` adds this to `~/.claude/settings.json` (merged with any hooks already there). If your settings file is not plain JSON (it has comments, say), `setup` leaves it alone and says so: add it by hand, then start a new session:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "python3 ~/.claude/skills/agent-eta/scripts/pilot.py hook", "timeout": 5 } ] }
    ]
  }
}
```

`pilot.py hook` prints nothing while tracking is off, and otherwise one line for the agent: time this task if the message starts a new coding task. It never fails and never creates the history file, so it cannot hold up a prompt.

**Other hosts** (Codex and anything else that reads an instruction file): one line in the global instructions. For Codex, `setup` writes it to `~/.codex/AGENTS.md` between `<!-- agent-eta -->` markers; for another host, add it yourself. This is less reliable than a hook, because the agent has to remember it.

```
At the start of each new coding task, run `python3 ~/.codex/skills/agent-eta/scripts/pilot.py sample`. If it answers "track": true, time the task with the agent-eta skill in quiet mode.
```

What to expect:

- A tracked task costs about a minute of extra inspection, and the agent says in one line that it is timing the task and what it expects. It does not stop to ask.
- The agent decides whether a message starts a coding task; questions and follow-ups are skipped. Some tasks will be missed.
- A task left open (the session ended first) is picked up next time. One untouched for 24 hours is closed by the script and kept out of the scores.
- A `recalibrate`, or a skill update with a new method number, starts the every-task phase again, because the correction is starting again too.
- The weekly report and the export mark each task `auto` or not, so tasks you chose to time can be told apart from the sample.
- When a week has passed and 5 verified tasks have closed since the last review, closing a task reminds you once per tracked task until you run one. `week --review` marks the review done; a plain `week` (which the agent reads to size quotes) does not.

## How estimates work

<p align="center">
  <img src="assets/agent-eta-how-it-works.png" alt="How it works, in four steps: Quote, the agent sizes the task against your logged work; Time, the clock runs until the work is verified and pauses when you step away; Close, the real minutes are stored; Learn, your results pull the next estimate toward what really happens. Every finished task feeds the next quote.">
</p>

Each quote records three things: the agent's ordinary first guess, an inspected estimate that considers reuse, testing and rework, and the median of your own finished tasks of the same kind. The adjusted estimate corrects the inspected one by how far off past quotes were, leaning on same-model history first and shrinking toward no correction while history is thin. The range then widens to where earlier runs actually landed.

The full method (cohorts, shrinkage, range widening, method numbers, scoring rules) and the author's first review are in [docs/METHOD.md](docs/METHOD.md).

## What it runs and what it touches

- **Two hooks, both local.** On session start, `python3 scripts/pilot.py welcome` prints one line the first time only. On each prompt, `python3 scripts/pilot.py hook` reads the history file and, while tracking is on, adds one line of context for the agent. Neither writes anything else, and both stay silent and exit cleanly if anything goes wrong.
- **One script, the Python standard library only.** No packages are installed and nothing is downloaded.
- **No network.** Nothing is sent anywhere. The plugin makes no network requests.
- **Files it writes:** `~/.agent-eta/history.sqlite3` (task sizes, estimates and timings, plus the titles you or the agent give tasks) and `~/.agent-eta/calibration.md`. Set `AGENT_ETA_DB` to keep them elsewhere. Delete the folder to delete everything.
- **Only when you ask:** `setup` edits `~/.claude/settings.json` (one hook entry) and `~/.codex/AGENTS.md` (one marked block), keeping a backup first; `setup --remove` takes them out. `export` prints numbers only.

## Your numbers stay yours

What a review finds is written to `calibration.md` beside the history file (`pilot.py calibration` prints it), and the skill reads it before every quote. Nothing about one person's results is kept in `SKILL.md`, so installing the skill gives you the method and not someone else's numbers.

## Sharing your numbers

Nothing is sent anywhere unless you send it. `pilot.py export` prints your closed tasks as numbers and settings only, and `pilot.py export --out my-runs.json` writes them to a file:

- Included: host, model, effort, category, shape, whether the task was tracked automatically, the ordinary guess, the low / mid / high you were quoted, the adjusted estimate and what it was corrected from, the outcome, verified session minutes, the month of the quote, and the method number.
- Left out: task titles, project names, finish lines, risks, evidence, notes, task IDs and exact dates. Each row has a `key`, a one-way hash of the local task ID, so the same task exported twice can be counted once.

Host, model and effort are whatever was typed into the quote, so read the file before you share it. There is no shared baseline yet: the export exists so that runs logged now can be pooled later, by method number, once enough people have some. If you change how `SKILL.md` tells the agent to size a task, raise `METHOD` in `scripts/pilot.py` in the same change.

## Uninstall

- Plugin: `/plugin uninstall agent-eta`.
- Clone: run `python3 <clone>/scripts/pilot.py setup --remove` (takes the hook and the Codex block back out), then delete the folder.
- Your history stays in `~/.agent-eta` until you delete it.

## Releasing (maintainers)

The images in `assets/` are drawn from `assets/src/visuals.html`; `node assets/src/render.mjs` redraws them (it needs Playwright, and ffmpeg for the GIFs).

Plugin users only receive a change when the version moves. In one commit: raise `version` in `.claude-plugin/plugin.json` and the matching entry in `.claude-plugin/marketplace.json` (a test checks they agree), then tag it with `claude plugin tag .` and push the tag. Raise `METHOD` in `scripts/pilot.py` too when `SKILL.md` changes how a task is sized.

## License

MIT. See `LICENSE`.
