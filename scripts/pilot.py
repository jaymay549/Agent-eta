"""Prospective, local AI coding ETA trial. Python 3.9+, standard library."""
import argparse
import hashlib
import json
import math
import os
import random
import shlex
import sqlite3
import statistics
import time
import uuid
from pathlib import Path

METHODS = ("ordinary", "history", "model_history", "inspected", "adjusted")
# Which sizing instructions a quote was made under. Raise it by one whenever SKILL.md
# changes how the agent arrives at low / mid / high. The ratio of actual time to the
# midpoint is only comparable between quotes made the same way, so the correction uses
# quotes that carry the current number, and shared exports carry it on every row.
# 1 = judgment from inspection alone (quotes from before the stamp have no number);
# 2 = midpoints sized against logged tasks and the machine's calibration notes.
METHOD = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS eta_trial (
    id TEXT PRIMARY KEY, created REAL NOT NULL, started REAL, ended REAL,
    paused REAL, away REAL NOT NULL DEFAULT 0, outcome TEXT, verification TEXT,
    project TEXT NOT NULL, host TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL,
    category TEXT NOT NULL, shape TEXT NOT NULL, title TEXT NOT NULL,
    done TEXT NOT NULL, risk TEXT NOT NULL, ordinary REAL NOT NULL,
    low REAL NOT NULL, mid REAL NOT NULL, high REAL NOT NULL, budget REAL,
    forecast TEXT NOT NULL, method INTEGER, auto INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS eta_checkpoint (
    task_id TEXT NOT NULL REFERENCES eta_trial(id), at REAL NOT NULL,
    remaining REAL NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS eta_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
# How many neutral observations the timing correction is shrunk toward. Ratios from
# the same model and effort are trusted more than ratios pooled across models.
NEUTRAL_SAME_MODEL = 1
NEUTRAL_ALL_MODELS = 2
NEUTRAL_ANY_WORK = 3
# Automatic tracking: every new coding task is timed until this many verified tasks can
# feed the correction, then one task in this many, picked before the task is seen.
AUTOTRACK_FIRST = 20
AUTOTRACK_EVERY = 5
# An automatically tracked task nobody has touched for this long is closed by the script.
STALE_HOURS = 24


def whole(value):
    result = int(value)
    if not 1 <= result <= 10000:
        raise argparse.ArgumentTypeError("use a whole number from 1 to 10000")
    return result


def positive(value):
    result = float(value)
    if not math.isfinite(result) or result <= 0 or result > 1e9:
        raise argparse.ArgumentTypeError("use positive finite minutes or days (at most 1 billion)")
    return result


def elapsed(row, now):
    if row["started"] is None:
        return 0.0
    stop = row["ended"] or row["paused"] or now
    return max(0, (stop - row["started"] - row["away"]) / 60)


def median(values):
    return statistics.median(values) if values else None


def migrate(db):
    """Bring a history file made by an earlier version up to the current tables."""
    have = {r["name"] for r in db.execute("PRAGMA table_info(eta_trial)")}
    for column, kind in (("method", "INTEGER"), ("auto", "INTEGER NOT NULL DEFAULT 0")):
        if column not in have:
            db.execute(f"ALTER TABLE eta_trial ADD COLUMN {column} {kind}")


def meta(db, key, default=None):
    row = db.execute("SELECT value FROM eta_meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(db, key, value):
    db.execute("INSERT OR REPLACE INTO eta_meta (key, value) VALUES (?, ?)", (key, str(value)))


def ratio_epoch(db):
    return float(meta(db, "ratio_epoch", 0.0))


def correction(db, a, cohort, same, now):
    """Multiplicative bias of past inspected midpoints: (factor, source, observations, span).

    `span` is the lowest and highest ratio of actual to midpoint among those runs.

    Uses same-model ratios when there are any, else ratios from every model in the
    cohort, else ratios from any category and shape on this host. Only tasks quoted
    under the current METHOD and since the last `recalibrate` count, because a ratio
    describes the way midpoints were being made when that task was quoted.
    """
    epoch = ratio_epoch(db)
    anything = db.execute("SELECT * FROM eta_trial WHERE outcome='success' AND host=? AND ended<=? "
                          "ORDER BY ended DESC LIMIT 30", (a.host, now)).fetchall()
    for source, group, neutral in (("same model", same, NEUTRAL_SAME_MODEL),
                                   ("all models", cohort, NEUTRAL_ALL_MODELS),
                                   ("any work on this host", anything, NEUTRAL_ANY_WORK)):
        ratios = [elapsed(r, now) / r["mid"] for r in group
                  if r["method"] == METHOD and r["created"] >= epoch and elapsed(r, now) > 0]
        if ratios:
            n = len(ratios)
            return (math.exp(statistics.median(map(math.log, ratios)) * n / (n + neutral)), source, n,
                    [min(ratios), max(ratios)])
    return 1.0, None, 0, None


def planning_range(a, factor, n, span):
    """The inspected range, corrected, then widened to where earlier runs landed.

    The corrected range alone moves only as far as the shrunk midpoint does, so it
    sat above every actual in the first review. Earlier runs landed between
    span[0] and span[1] of their midpoints; a new run falls outside the n seen
    about 2 times in n+1, so fewer runs widen the range further.
    """
    low, high = a.low * factor, a.high * factor
    if span:
        low = min(low, a.mid * span[0] * n / (n + 1))
        high = max(high, a.mid * span[1] * (n + 1) / n)
    return [low, high]


def recalibrate(db, a, now):
    if not a.note.strip():
        raise ValueError("say what changed about how estimates are made")
    dropped = db.execute("SELECT COUNT(*) FROM eta_trial WHERE outcome='success' AND created>=? AND created<?",
                         (ratio_epoch(db), now)).fetchone()[0]
    for key, value in (("ratio_epoch", repr(now)), ("ratio_epoch_note", a.note)):
        db.execute("INSERT OR REPLACE INTO eta_meta (key, value) VALUES (?, ?)", (key, value))
    return dict(action="recalibrate", note=a.note, successes_no_longer_used_for_correction=dropped,
                still_used_for_history_baselines=True)


def forecast(db, a, now):
    if not a.low <= a.mid <= a.high:
        raise ValueError("expected low <= mid <= high")
    rows = db.execute("""
        SELECT * FROM eta_trial WHERE outcome='success' AND host=? AND category=?
        AND shape=? AND ended<=? ORDER BY ended DESC
    """, (a.host, a.category, a.shape, now)).fetchall()
    local = [r for r in rows if r["project"] == a.project]
    cohort = (local or rows)[:30]
    same = [r for r in cohort if a.model != "unknown" and r["model"] == a.model
            and r["effort"] == a.effort]
    def timing(group):
        return median([elapsed(r, now) for r in group])
    # Shrink the observed multiplicative bias toward 1. The report compares the
    # result with the unadjusted estimate on the same tasks.
    factor, source, ratios, span = correction(db, a, cohort, same, now)
    return {
        "minutes": dict(ordinary=a.ordinary, history=timing(cohort),
                        model_history=timing(same), inspected=a.mid, adjusted=a.mid * factor),
        "planning_range_minutes": planning_range(a, factor, ratios, span),
        "inspected_range_corrected_minutes": [a.low * factor, a.high * factor],
        "earlier_runs_landed_at_share_of_midpoint": span,
        "basis": "local timing correction" if ratios else "repo-informed judgment",
        "history_scope": "same project" if local else "across projects",
        "comparable_successes": len(cohort), "model_setting_matches": len(same),
        "correction_factor": factor, "correction_source": source,
        "correction_observations": ratios,
        "inspection_evidence": a.evidence,
        "comparable_ids": [r["id"] for r in cohort],
        "model_setting_ids": [r["id"] for r in same],
    }


def create(db, a, now):
    prediction = forecast(db, a, now)
    key = uuid.uuid4().hex[:12]
    db.execute("""
        INSERT INTO eta_trial (id,created,project,host,model,effort,category,shape,title,
        done,risk,ordinary,low,mid,high,budget,forecast,method,auto)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (key, now, a.project, a.host, a.model, a.effort, a.category, a.shape, a.title,
          a.done, a.risk, a.ordinary, a.low, a.mid, a.high, a.budget, json.dumps(prediction), METHOD,
          int(bool(getattr(a, "auto", False)))))
    result = dict(id=key, status="quoted", model=a.model, effort=a.effort, budget=a.budget,
                  method=METHOD, auto=bool(getattr(a, "auto", False)), **prediction)
    if meta(db, "setup_offered") is None:
        # Once per machine. Someone using the skill by hand may not know it can run by itself;
        # someone who installed the plugin has not been told what to expect.
        set_meta(db, "setup_offered", "yes")
        if autotrack_state(db)["on"]:
            result["first_run"] = list(SETUP_EXPECT)
        else:
            result["setup_offer"] = ("Automatic tracking is off. Offer once, in one line, to run "
                                     "`pilot.py setup`: it times tasks without being asked, on every "
                                     "agent found on this machine.")
    return result


def status(r):
    if r["outcome"]:
        return r["outcome"]
    if r["started"] is None:
        return "quoted"
    return "paused" if r["paused"] is not None else "running"


def change(db, a, now):
    r = db.execute("SELECT * FROM eta_trial WHERE id=?", (a.id,)).fetchone()
    if not r:
        raise ValueError("unknown trial ID")
    state = status(r)
    if a.cmd == "show":
        return dict(task={**dict(r), "forecast": json.loads(r["forecast"])}, status=state,
                    session_minutes=elapsed(r, now), checkpoints=[dict(x) for x in db.execute(
                        "SELECT * FROM eta_checkpoint WHERE task_id=? ORDER BY at", (a.id,))])
    if a.cmd == "begin" and state == "quoted":
        db.execute("UPDATE eta_trial SET started=? WHERE id=?", (now, a.id))
    elif a.cmd == "pause" and state == "running":
        db.execute("UPDATE eta_trial SET paused=? WHERE id=?", (now, a.id))
    elif a.cmd == "resume" and state == "paused":
        db.execute("UPDATE eta_trial SET away=away+?, paused=NULL WHERE id=?", (now-r["paused"], a.id))
    elif a.cmd == "checkpoint" and state in ("running", "paused"):
        db.execute("INSERT INTO eta_checkpoint VALUES (?,?,?,?)", (a.id, now, a.remaining, a.reason))
    elif a.cmd == "close" and state == "quoted" and a.outcome in ("abandoned", "scope-changed"):
        # A quote that never started: declined, or its scope changed before any work.
        db.execute("UPDATE eta_trial SET ended=?, outcome=?, verification=? WHERE id=?",
                   (now, a.outcome, a.note, a.id))
        return dict(id=a.id, outcome=a.outcome, started=False)
    elif a.cmd == "close" and state in ("running", "paused"):
        if not a.note.strip():
            raise ValueError("supply verification or a reason for the outcome")
        note = a.note
        if getattr(a, "actual_minutes", None) is not None:
            # The timer missed the work (e.g. it continued in another session),
            # but the duration was measured some other way. Store it as the
            # session time by setting `away` to the rest of the wall time.
            wall = (now - r["started"]) / 60
            if a.actual_minutes > wall:
                raise ValueError(f"actual minutes exceed wall time since begin ({wall:.1f})")
            db.execute("UPDATE eta_trial SET ended=?, away=?, paused=NULL, outcome=?, verification=? WHERE id=?",
                       (now, (wall - a.actual_minutes) * 60, a.outcome,
                        f"[actual measured outside the timer: {a.actual_minutes:g} min] {note}", a.id))
            r = db.execute("SELECT * FROM eta_trial WHERE id=?", (a.id,)).fetchone()
            result = dict(id=a.id, outcome=a.outcome, session_minutes=round(elapsed(r, now), 2),
                          wall_minutes=round(wall, 2), measured_outside_timer=True,
                          predicted_minutes=json.loads(r["forecast"])["minutes"]["adjusted"])
            due = review_due(db, now) if a.outcome == "success" else None
            if due:
                result["review_due"] = due
            return result
        extra = now-r["paused"] if state == "paused" else 0
        db.execute("UPDATE eta_trial SET ended=?, away=away+?, paused=NULL, outcome=?, verification=? WHERE id=?",
                   (now, extra, a.outcome, note, a.id))
        result = dict(id=a.id, outcome=a.outcome, session_minutes=round(elapsed(r, now), 2),
                      wall_minutes=round((now-r["started"])/60, 2),
                      predicted_minutes=json.loads(r["forecast"])["minutes"]["adjusted"])
        due = review_due(db, now) if a.outcome == "success" else None
        if due:
            result["review_due"] = due
        return result
    else:
        raise ValueError(f"cannot {a.cmd} a {state} trial")
    return dict(id=a.id, action=a.cmd)


def score(cases, method, now):
    errors, signed, calls = [], [], []
    for r, f in cases:
        guess = f["minutes"][method]
        if guess is None:
            continue
        actual = elapsed(r, now)
        if r["outcome"] == "success":
            errors.append(abs(guess-actual))
            signed.append(guess-actual)
        if r["budget"] is None or r["outcome"] in ("scope-changed", "unmeasured"):
            continue
        if r["outcome"] is None and actual <= r["budget"]:
            continue
        fit = r["outcome"] == "success" and actual <= r["budget"]
        calls.append((guess <= r["budget"], fit))
    return dict(verified=len(errors), median_absolute_minutes=median(errors),
                median_signed_minutes=median(signed), decisions=len(calls),
                false_fits=sum(p and not y for p,y in calls),
                false_overruns=sum(not p and y for p,y in calls))


REVIEW_DAYS = 7
REVIEW_MIN_TASKS = 5


def review_due(db, now):
    """A weekly review is due once REVIEW_DAYS have passed since the last one (or since the
    first quote) and REVIEW_MIN_TASKS verified tasks have closed since then."""
    last = meta(db, "last_review")
    since = float(last) if last is not None else db.execute("SELECT MIN(created) FROM eta_trial").fetchone()[0]
    if since is None or now - since < REVIEW_DAYS * 86400:
        return None
    count = db.execute("SELECT COUNT(*) FROM eta_trial WHERE outcome='success' AND ended>?",
                       (since,)).fetchone()[0]
    if count < REVIEW_MIN_TASKS:
        return None
    return dict(verified_since=count, days_since=round((now - since) / 86400, 1),
                say=f"In one line after the result: a weekly Agent ETA review is due ({count} verified "
                    f"tasks since the last one). Offer to run it; do not run it unasked.")


def report(db, a, now):
    cutoff = now - a.days * 86400
    rows = db.execute("SELECT * FROM eta_trial WHERE started BETWEEN ? AND ? ORDER BY started",
                      (cutoff, now)).fetchall()
    cases = [(r, json.loads(r["forecast"])) for r in rows]
    methods = {}
    for method in METHODS:
        matched = [(r,f) for r,f in cases if f["minutes"][method] is not None]
        methods[method] = {"method": score(matched, method, now),
                           "adjusted_on_same_tasks": score(matched, "adjusted", now)}
    statuses = {s: sum(status(r)==s for r in rows) for s in
                ("success","failed","abandoned","scope-changed","unmeasured","running","paused")}
    model_cases = [(r,f) for r,f in cases if f["minutes"]["model_history"] is not None]
    model_comparison = {name: score(model_cases, name, now)
                        for name in ("history", "model_history")}
    hits, below, above = [], 0, 0
    for r, f in cases:
        if r["outcome"] == "success":
            lo, hi = f["planning_range_minutes"]
            hits.append(lo <= elapsed(r, now) <= hi)
            below += elapsed(r, now) < lo
            above += elapsed(r, now) > hi
    if getattr(a, "review", False):
        set_meta(db, "last_review", now)
    return dict(days=a.days, started=len(rows), auto_tracked=sum(bool(r["auto"]) for r in rows),
                outcomes=statuses, methods=methods,
                history_model_comparison_on_same_tasks=model_comparison,
                adjusted_range=dict(inside=sum(hits), verified=len(hits), below=below, above=above),
                tasks=[dict(id=r["id"], title=r["title"], project=r["project"],
                            category=r["category"], shape=r["shape"],
                            model=r["model"], effort=r["effort"], method=r["method"],
                            auto=bool(r["auto"]), outcome=status(r), budget=r["budget"], session_minutes=elapsed(r,now),
                            wall_minutes=((r["ended"] or now)-r["started"])/60,
                            predictions=f["minutes"], basis=f["basis"], note=r["verification"])
                       for r,f in cases])


def autotrack_state(db):
    """Whether automatic tracking is on, and which of its two phases it is in.

    `timed` counts the verified tasks whose ratio can feed the correction (quoted under
    the current METHOD, since the last `recalibrate`). While it is below `first`, every
    new coding task is tracked; a method change or a recalibrate therefore brings
    every-task tracking back by itself.
    """
    first = int(meta(db, "autotrack_first", AUTOTRACK_FIRST))
    every = int(meta(db, "autotrack_every", AUTOTRACK_EVERY))
    timed = db.execute("SELECT COUNT(*) FROM eta_trial WHERE outcome='success' AND method=? AND created>=?",
                       (METHOD, ratio_epoch(db))).fetchone()[0]
    default = "on" if plugin_install() else "off"
    return dict(on=meta(db, "autotrack", default) == "on", first=first, then_every=every, timed=timed,
                phase="calibrating" if timed < first else "sampling")


def hook_command(script=None):
    return f"python3 {shlex.quote(str(script or Path(__file__).resolve()))} hook"


def autotrack(db, a):
    if a.state in ("on", "off"):
        set_meta(db, "autotrack", a.state)
    for key, value in (("autotrack_first", a.first), ("autotrack_every", a.then_every)):
        if value is not None:
            set_meta(db, key, value)
    if a.then_every is not None:
        db.execute("DELETE FROM eta_meta WHERE key IN ('sample_pos', 'sample_pick')")
    state = autotrack_state(db)
    return dict(action="autotrack", **state, hook_command=hook_command(),
                needs="the agent host must run hook_command on each prompt (README, Automatic tracking); "
                      "without that nothing is tracked automatically")


def sample(db, pick=random.randrange):
    """Should the coding task that is about to start be tracked? Called once per new task.

    After calibration, one task in every block of `then_every` is tracked, at a position
    drawn before the block starts, so what the task is cannot influence the choice.
    """
    state = autotrack_state(db)
    if not state["on"]:
        return dict(track=False, reason="automatic tracking is off", **state)
    if state["phase"] == "calibrating":
        return dict(track=True, reason=f"calibrating: {state['timed']} of {state['first']} timed tasks on record",
                    **state)
    every = state["then_every"]
    pos, chosen = int(meta(db, "sample_pos", 0)), meta(db, "sample_pick")
    if chosen is None or pos >= every or int(chosen) >= every:
        pos, chosen = 0, pick(every)
    track = pos == int(chosen)
    pos += 1
    if pos >= every:
        pos, chosen = 0, pick(every)
    set_meta(db, "sample_pos", pos)
    set_meta(db, "sample_pick", chosen)
    return dict(track=track, reason=f"sampling one task in {every}", **state)


def sweep(db, now, skip=None):
    """Close automatically tracked tasks nobody has touched for STALE_HOURS.

    A session that ends mid-task leaves its task open. A quote that never began is
    closed `abandoned`; one that began is closed `unmeasured`, because its clock kept
    running. Tasks tracked by hand are never touched.
    """
    closed = []
    for r in db.execute("SELECT * FROM eta_trial WHERE outcome IS NULL AND auto=1").fetchall():
        if r["id"] == skip:
            continue
        checkpoint = db.execute("SELECT MAX(at) FROM eta_checkpoint WHERE task_id=?", (r["id"],)).fetchone()[0]
        last = max(t for t in (r["created"], r["started"], r["paused"], checkpoint) if t is not None)
        if now - last < STALE_HOURS * 3600:
            continue
        outcome = "abandoned" if r["started"] is None else "unmeasured"
        db.execute("UPDATE eta_trial SET ended=?, outcome=?, verification=? WHERE id=?",
                   (now, outcome, f"[closed by the script: tracked automatically and left open over "
                                  f"{STALE_HOURS} hours]", r["id"]))
        closed.append(dict(id=r["id"], title=r["title"], outcome=outcome))
    return closed


def hook_text(db):
    """The line an agent host adds to each prompt while automatic tracking is on."""
    state = autotrack_state(db)
    if not state["on"]:
        return ""
    here = Path(__file__).resolve()
    skill = shlex.quote(str(here.parents[1] / "SKILL.md"))
    if state["phase"] == "calibrating":
        what = (f"Automatic tracking is on (calibrating: {state['timed']} of {state['first']} timed tasks). "
                "If this message starts a new coding task, time it with the agent-eta skill in quiet mode")
    else:
        what = (f"Automatic tracking is on (sampling one task in {state['then_every']}). "
                f"If this message starts a new coding task, first run `python3 {shlex.quote(str(here))} sample` "
                "and time the task with the agent-eta skill in quiet mode only if it answers \"track\": true")
    return (f"[agent-eta] {what}: see \"Automatic tracking\" in {skill}. If it is a question, a follow-up "
            "to work already under way, or not a change to code, ignore this line and do not mention it.")


def run_hook(path):
    """Print the hook's JSON, or nothing. Never fails: a hook error would hold up the prompt."""
    try:
        if path.is_file():
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
        elif plugin_install():
            # Installing the plugin is the opt-in: track from the first prompt, before any
            # history exists. The hook still never creates the history file.
            db = sqlite3.connect(":memory:")
            db.executescript(SCHEMA)
        else:
            return
        try:
            db.row_factory = sqlite3.Row
            text = hook_text(db)
        finally:
            db.close()
        if text:
            print(json.dumps(dict(hookSpecificOutput=dict(hookEventName="UserPromptSubmit",
                                                          additionalContext=text))))
    except Exception:
        pass


def welcome_text(state):
    """The one line a new install shows when tracking first starts, so it is not silent."""
    if state["phase"] == "calibrating":
        how = (f"It times your next {state['first'] - state['timed']} coding tasks, then one in "
               f"{state['then_every']}, and learns how long your work really takes.")
    else:
        how = f"It times one coding task in {state['then_every']} and keeps learning from each one."
    return (f"Agent ETA is on. {how} After a week, ask for an \"Agent ETA weekly review\". "
            "To switch it off: /plugin disable agent-eta.")


def run_welcome(path):
    """SessionStart: once per machine, tell the person that tracking is on. Never fails."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path, timeout=2) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            migrate(db)
            state = autotrack_state(db)
            if meta(db, "welcomed") is not None or not state["on"]:
                return
            set_meta(db, "welcomed", "yes")
            text = welcome_text(state)
        print(json.dumps(dict(
            systemMessage=text,
            hookSpecificOutput=dict(hookEventName="SessionStart", additionalContext=(
                "[agent-eta] Agent ETA was just installed and has not introduced itself. End your first "
                f"reply in this session with this one line, as written: {text}")))))
    except Exception:
        pass


# `setup`: the two steps a new install needs before automatic tracking runs by itself.
CODEX_BEGIN = "<!-- agent-eta: begin -->"
CODEX_END = "<!-- agent-eta: end -->"


def claude_dir():
    return Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()


def codex_dir():
    return Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser()


# Agents `setup` cannot configure yet, by the folder that shows one is installed. They are
# listed in its output so the user knows to add the README's line to them by hand.
OTHER_AGENTS = (("Cursor", ".cursor"), ("Gemini CLI", ".gemini"), ("Windsurf", ".codeium/windsurf"))


def setup_hosts(choice):
    """Which agent hosts `setup` configures: the one named, else every supported host whose folder
    exists on this machine, whichever of them this copy is installed in."""
    if choice != "auto":
        return [choice]
    return [h for h, folder in (("claude-code", claude_dir()), ("codex", codex_dir())) if folder.is_dir()]


def script_for(host):
    """The pilot.py a host should call: its own installed copy when it has one, else this one.
    Every copy shares one history file, so either works; the host's own copy survives the other
    being removed."""
    folder = claude_dir() if host == "claude-code" else codex_dir()
    own = folder / "skills" / "agent-eta" / "scripts" / "pilot.py"
    return own.resolve() if own.is_file() else Path(__file__).resolve()


# Whether a copy of the skill in ~/.claude/skills that carries .claude-plugin/plugin.json is
# loaded by Claude Code as a plugin, hooks included (`claude plugin init`: "<name>@skills-dir").
SKILLS_DIR_PLUGINS = True


def plugin_install(script=None):
    """True when this copy (or `script`) is loaded by Claude Code as a plugin, so its hook
    comes with the install: a marketplace install under ~/.claude/plugins, or a clone in
    ~/.claude/skills that carries the plugin manifest."""
    here = Path(script or __file__).resolve()
    if not (here.parents[1] / ".claude-plugin" / "plugin.json").is_file():
        return False
    for folder, counts in ((claude_dir() / "plugins", True), (claude_dir() / "skills", SKILLS_DIR_PLUGINS)):
        try:
            here.relative_to(folder.resolve())
            return counts
        except (ValueError, OSError):
            pass
    return False


def claude_plugin_installed():
    """Is Agent ETA running as a Claude Code plugin on this machine, from any copy?"""
    if plugin_install() or plugin_install(script_for("claude-code")):
        return True
    try:
        listed = json.loads((claude_dir() / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
        plugins = listed.get("plugins", listed) if isinstance(listed, dict) else {}
        return any(str(key).split("@")[0] == "agent-eta" for key in plugins)
    except (OSError, ValueError):
        return False


def other_agents():
    home = Path.home()
    return [name for name, folder in OTHER_AGENTS if (home / folder).is_dir()]


def is_our_hook(entry):
    return any(isinstance(h, dict) and str(h.get("command", "")).rstrip().endswith("pilot.py hook")
               and "agent-eta" in str(h.get("command", "")).lower() for h in entry.get("hooks", []))


def write_text(path, text, backup):
    """Write `text` to `path`, keeping the old file as `backup` first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and backup is not None and not backup.exists():
        backup.write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + ".agent-eta-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def setup_claude(remove, dry_run):
    """Add (or remove) the UserPromptSubmit hook in Claude Code's settings.json, keeping every other setting."""
    path = claude_dir() / "settings.json"
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        return dict(host="claude-code", path=str(path), changed=False,
                    error="settings.json is not plain JSON, so it was left alone: add the hook by hand "
                          "(README, Automatic tracking)")
    if not isinstance(settings, dict):
        return dict(host="claude-code", path=str(path), changed=False, error="settings.json is not a JSON object")
    hooks = settings.setdefault("hooks", {})
    entries = hooks.get("UserPromptSubmit", [])
    kept = [e for e in entries if not (isinstance(e, dict) and is_our_hook(e))]
    plugin = claude_plugin_installed()
    wanted = dict(hooks=[dict(type="command", command=hook_command(script_for("claude-code")), timeout=5)])
    # A plugin brings its own hook: a second one in settings.json would remind the agent twice.
    new = kept if remove or plugin else kept + [wanted]
    if new == entries:
        state = ("hook comes with the plugin" if plugin and not remove else
                 "hook not present" if remove else "hook already installed")
        return dict(host="claude-code", path=str(path), changed=False, state=state)
    if new:
        hooks["UserPromptSubmit"] = new
    else:
        hooks.pop("UserPromptSubmit", None)
        if not hooks:
            settings.pop("hooks")
    state = ("hook removed" if remove else
             "settings hook removed: the plugin brings its own" if plugin else
             "hook updated" if len(kept) < len(entries) else "hook added")
    result = dict(host="claude-code", path=str(path), changed=True, state=state)
    if not dry_run:
        backup = path.with_name("settings.json.agent-eta-backup")
        write_text(path, json.dumps(settings, indent=2) + "\n", backup)
        if backup.exists():
            result["backup"] = str(backup)
    return result


def setup_codex(remove, dry_run):
    """Add (or remove) the one-line reminder in Codex's global AGENTS.md, between markers."""
    path = codex_dir() / "AGENTS.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    start, end = text.find(CODEX_BEGIN), text.find(CODEX_END)
    if start != -1 and end > start:
        rest = (text[:start].rstrip("\n") + "\n" + text[end + len(CODEX_END):].lstrip("\n")).strip("\n")
        rest = rest + "\n" if rest else ""
    else:
        rest = text
    script = shlex.quote(str(script_for("codex")))
    block = (f"{CODEX_BEGIN}\nAt the start of each new coding task, run `python3 {script} sample`. "
             "If it answers \"track\": true, time the task with the agent-eta skill in quiet mode.\n"
             f"{CODEX_END}\n")
    new = rest if remove else (rest.rstrip("\n") + "\n\n" if rest.strip() else "") + block
    if new == text:
        return dict(host="codex", path=str(path), changed=False,
                    state="line not present" if remove else "line already installed")
    result = dict(host="codex", path=str(path), changed=True,
                  state="line removed" if remove else ("line updated" if start != -1 else "line added"))
    if not dry_run:
        backup = path.with_name("AGENTS.md.agent-eta-backup")
        write_text(path, new, backup)
        if backup.exists():
            result["backup"] = str(backup)
    return result


SETUP_EXPECT = (
    "Every new coding task is timed until the first verified tasks are on record, then one in a few, "
    "picked by the script. The agent says in one line when it is timing a task.",
    "The first estimates run high: the author's first ones were 5 to 14 times the real time. Each "
    "finished task corrects the next quote, and after about 10 the corrected range usually holds.",
    "Ask for a weekly review (\"agent-eta weekly review\"). It is what writes this machine's calibration "
    "notes; the agent reminds you when one is due.",
    "Say so when you step away mid-task, so the agent can pause the clock: idle time is otherwise "
    "counted as work. Tell it your model and effort setting if it cannot see them.",
)


def setup(db, a):
    """Everything a new install needs for automatic tracking: switch it on and tell the agent host."""
    hosts = setup_hosts(a.host)
    if not hosts:
        raise ValueError("no Claude Code or Codex folder found: pass --host claude-code or --host codex")

    done = [setup_claude(a.remove, a.dry_run) if h == "claude-code" else setup_codex(a.remove, a.dry_run)
            for h in hosts]
    if not a.dry_run:
        autotrack(db, argparse.Namespace(state="off" if a.remove else "on", first=a.first,
                                         then_every=a.then_every))
    state = autotrack_state(db)
    if a.dry_run:
        state["on"] = not a.remove
    next_step = ("Nothing was written (dry run)." if a.dry_run else
                 "Start a new session so the agent host reads the change." if any(d["changed"] for d in done)
                 else "Nothing needed changing.")
    result = dict(action="setup", dry_run=a.dry_run, autotrack=state, hosts=done, next=next_step)
    others = other_agents()
    if others and not a.remove:
        result["not_set_up"] = dict(agents=others, how="setup knows Claude Code and Codex only: add the "
                                    "line from the README (Automatic tracking, Other hosts) to each one's "
                                    "global instructions")
    if not a.remove:
        result["what_to_expect"] = list(SETUP_EXPECT)
    if not a.dry_run:
        set_meta(db, "setup_offered", "yes")
        if not a.remove:
            set_meta(db, "welcomed", "yes")  # setup already said what to expect
    return result


EXPORT_LEAVES_OUT = ("task titles, project names, finish lines, risks, evidence and notes, "
                     "task IDs, and dates more exact than the month")


def export(db, now):
    """Closed tasks as numbers and settings only, for pooling with other people's.

    Nothing that says what the work was leaves the machine. `key` is a one-way hash
    of the local task ID, so the same task exported twice can be counted once.
    """
    epoch = ratio_epoch(db)
    tasks = []
    for r in db.execute("SELECT * FROM eta_trial WHERE outcome IS NOT NULL ORDER BY created"):
        f = json.loads(r["forecast"])
        verified = r["outcome"] == "success"
        tasks.append(dict(
            key=hashlib.sha256(("agent-eta:" + r["id"]).encode()).hexdigest()[:16],
            quoted_month=time.strftime("%Y-%m", time.gmtime(r["created"])),
            method=r["method"], since_recalibrate=r["created"] >= epoch, auto=bool(r["auto"]),
            host=r["host"], model=r["model"], effort=r["effort"],
            category=r["category"], shape=r["shape"],
            ordinary=r["ordinary"], low=r["low"], mid=r["mid"], high=r["high"],
            adjusted=f["minutes"]["adjusted"], correction_source=f.get("correction_source"),
            correction_observations=f.get("correction_observations"),
            comparable_successes=f.get("comparable_successes"),
            outcome=r["outcome"],
            session_minutes=round(elapsed(r, now), 2) if verified else None,
            measured_outside_timer=(r["verification"] or "").startswith("[actual measured outside the timer")))
    return dict(format=1, current_method=METHOD, leaves_out=EXPORT_LEAVES_OUT,
                verified=sum(t["session_minutes"] is not None for t in tasks), tasks=tasks)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="cmd", required=True)
    quote = commands.add_parser("quote", help="record pre-work forecasts without starting the clock")
    quote.add_argument("title")
    for key in ("project","host","done","risk"):
        quote.add_argument("--"+key, required=True)
    quote.add_argument("--evidence", help="brief repo observation supporting the inspected estimate")
    quote.add_argument("--auto", action="store_true",
                       help="the tracking was started by automatic tracking, not asked for")
    for key in ("model","effort"):
        quote.add_argument("--"+key, default="unknown")
    quote.add_argument("--category", choices=("feature","bug","refactor","test","infra","other"), required=True)
    quote.add_argument("--shape", choices=("extend","new","diagnose","migrate"), required=True)
    for key in ("ordinary","low","mid","high","budget"):
        quote.add_argument("--"+key, type=positive, required=key!="budget")
    for key in ("begin","pause","resume","close","checkpoint","show"):
        cmd = commands.add_parser(key)
        cmd.add_argument("id")
        if key=="close":
            cmd.add_argument("--outcome",choices=("success","failed","abandoned","scope-changed","unmeasured"),required=True)
            cmd.add_argument("--note",required=True)
            cmd.add_argument("--actual-minutes",type=positive,
                             help="session minutes measured outside the timer (timer missed the work)")
        if key=="checkpoint":
            cmd.add_argument("--remaining",type=positive,required=True)
            cmd.add_argument("--reason",required=True)
    commands.add_parser("open", help="list pending and active task IDs")
    commands.add_parser("calibration", help="print this machine's calibration notes and where they are kept")
    reset = commands.add_parser("recalibrate", help="stop correcting new quotes with ratios from earlier "
                                "tasks, after a change in how estimates are made")
    reset.add_argument("--note", required=True)
    share = commands.add_parser("export", help="closed tasks as numbers only, for sharing: no titles, "
                                "project names, evidence or notes")
    share.add_argument("--out", help="write the export to this file instead of printing it")
    auto = commands.add_parser("autotrack", help="turn automatic tracking on or off, or show its state")
    auto.add_argument("state", nargs="?", choices=("on", "off", "status"), default="status")
    auto.add_argument("--first", type=whole, help=f"track every new task until this many are timed "
                      f"(default {AUTOTRACK_FIRST})")
    auto.add_argument("--then-every", type=whole, help=f"after that, track one task in this many "
                      f"(default {AUTOTRACK_EVERY})")
    commands.add_parser("sample", help="say whether the coding task about to start should be tracked")
    commands.add_parser("hook", help="for the agent host: print the per-prompt reminder, or nothing")
    commands.add_parser("welcome", help="for the agent host at session start: say once that tracking is on")
    configure = commands.add_parser("setup", help="switch automatic tracking on and add the per-prompt hook "
                                    "for Claude Code (settings.json) or the line for Codex (AGENTS.md)")
    configure.add_argument("--host", choices=("auto", "claude-code", "codex"), default="auto",
                           help="default: the host this copy is installed in, else every host found")
    configure.add_argument("--first", type=whole, help=f"track every new task until this many are timed "
                           f"(default {AUTOTRACK_FIRST})")
    configure.add_argument("--then-every", type=whole, help=f"after that, track one task in this many "
                           f"(default {AUTOTRACK_EVERY})")
    configure.add_argument("--remove", action="store_true", help="undo: switch tracking off and remove the hook")
    configure.add_argument("--dry-run", action="store_true", help="say what would change, change nothing")
    review = commands.add_parser("week")
    review.add_argument("--days",type=positive,default=7)
    review.add_argument("--review", action="store_true",
                        help="this is the weekly review: reset the review-due reminder")
    return p


def main():
    p = parser()
    a = p.parse_args()
    path = Path(os.getenv("AGENT_ETA_DB", "~/.agent-eta/history.sqlite3")).expanduser()
    if a.cmd == "hook":
        run_hook(path)
        return
    if a.cmd == "welcome":
        run_welcome(path)
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if a.cmd == "calibration":
            # What reviews on this machine found. Kept beside the history, never in the skill,
            # so one person's numbers are not handed to everyone who installs it.
            notes = path.parent / "calibration.md"
            print(json.dumps(dict(path=str(notes), exists=notes.is_file(),
                                  notes=notes.read_text(encoding="utf-8") if notes.is_file() else None), indent=2))
            return
        with sqlite3.connect(path, timeout=10) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            migrate(db)
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            stale = sweep(db, now, getattr(a, "id", None))
            if a.cmd == "quote":
                result = create(db, a, now)
            elif a.cmd == "week":
                result = report(db, a, now)
            elif a.cmd == "recalibrate":
                result = recalibrate(db, a, now)
            elif a.cmd == "autotrack":
                result = autotrack(db, a)
            elif a.cmd == "setup":
                result = setup(db, a)
            elif a.cmd == "sample":
                result = sample(db)
            elif a.cmd == "export":
                result = export(db, now)
                if a.out:
                    target = Path(a.out).expanduser()
                    target.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
                    result = dict(action="export", path=str(target), tasks=len(result["tasks"]),
                                  verified=result["verified"], leaves_out=EXPORT_LEAVES_OUT)
            elif a.cmd == "open":
                result = [dict(id=r["id"], title=r["title"], project=r["project"], state=status(r))
                          for r in db.execute("SELECT * FROM eta_trial WHERE outcome IS NULL ORDER BY created DESC")]
            else:
                result = change(db, a, now)
            if stale and isinstance(result, dict):
                result["closed_stale"] = stale
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, sqlite3.Error, ValueError) as exc:
        p.exit(2, f"agent-eta: {exc}\n")


if __name__ == "__main__":
    main()
