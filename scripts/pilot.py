"""Prospective, local AI coding ETA trial. Python 3.9+, standard library."""
import argparse
import hashlib
import json
import math
import os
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
    forecast TEXT NOT NULL, method INTEGER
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
    if "method" not in {r["name"] for r in db.execute("PRAGMA table_info(eta_trial)")}:
        db.execute("ALTER TABLE eta_trial ADD COLUMN method INTEGER")


def ratio_epoch(db):
    row = db.execute("SELECT value FROM eta_meta WHERE key='ratio_epoch'").fetchone()
    return float(row["value"]) if row else 0.0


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
        done,risk,ordinary,low,mid,high,budget,forecast,method) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (key, now, a.project, a.host, a.model, a.effort, a.category, a.shape, a.title,
          a.done, a.risk, a.ordinary, a.low, a.mid, a.high, a.budget, json.dumps(prediction), METHOD))
    return dict(id=key, status="quoted", model=a.model, effort=a.effort, budget=a.budget,
                method=METHOD, **prediction)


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
            return dict(id=a.id, outcome=a.outcome, session_minutes=round(elapsed(r, now), 2),
                        wall_minutes=round(wall, 2), measured_outside_timer=True,
                        predicted_minutes=json.loads(r["forecast"])["minutes"]["adjusted"])
        extra = now-r["paused"] if state == "paused" else 0
        db.execute("UPDATE eta_trial SET ended=?, away=away+?, paused=NULL, outcome=?, verification=? WHERE id=?",
                   (now, extra, a.outcome, note, a.id))
        return dict(id=a.id, outcome=a.outcome, session_minutes=round(elapsed(r, now), 2),
                    wall_minutes=round((now-r["started"])/60, 2),
                    predicted_minutes=json.loads(r["forecast"])["minutes"]["adjusted"])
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
    return dict(days=a.days, started=len(rows), outcomes=statuses, methods=methods,
                history_model_comparison_on_same_tasks=model_comparison,
                adjusted_range=dict(inside=sum(hits), verified=len(hits), below=below, above=above),
                tasks=[dict(id=r["id"], title=r["title"], project=r["project"],
                            category=r["category"], shape=r["shape"],
                            model=r["model"], effort=r["effort"], method=r["method"],
                            outcome=status(r), budget=r["budget"], session_minutes=elapsed(r,now),
                            wall_minutes=((r["ended"] or now)-r["started"])/60,
                            predictions=f["minutes"], basis=f["basis"], note=r["verification"])
                       for r,f in cases])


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
            method=r["method"], since_recalibrate=r["created"] >= epoch,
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
    review = commands.add_parser("week")
    review.add_argument("--days",type=positive,default=7)
    return p


def main():
    p = parser()
    a = p.parse_args()
    path = Path(os.getenv("AGENT_ETA_DB", "~/.agent-eta/history.sqlite3")).expanduser()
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
            if a.cmd == "quote":
                result = create(db, a, now)
            elif a.cmd == "week":
                result = report(db, a, now)
            elif a.cmd == "recalibrate":
                result = recalibrate(db, a, now)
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
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, sqlite3.Error, ValueError) as exc:
        p.exit(2, f"agent-eta: {exc}\n")


if __name__ == "__main__":
    main()
