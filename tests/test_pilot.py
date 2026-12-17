import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import pilot


class TrialTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(pilot.SCHEMA)
        self.parser = pilot.parser()
        self.clock = 1000000
        # Never read this machine's real Claude Code or Codex folders: a copy installed in
        # ~/.claude/skills is itself a plugin install, which changes the defaults under test.
        isolated = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(isolated, ignore_errors=True))
        patcher = unittest.mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(isolated / "claude"),
                                                         "CODEX_HOME": str(isolated / "codex")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def act(self, *args):
        a = self.parser.parse_args(args)
        with self.db:
            if a.cmd == "quote":
                return pilot.create(self.db, a, self.clock)
            if a.cmd == "week":
                return pilot.report(self.db, a, self.clock)
            if a.cmd == "recalibrate":
                return pilot.recalibrate(self.db, a, self.clock)
            if a.cmd == "export":
                return pilot.export(self.db, self.clock)
            if a.cmd == "autotrack":
                return pilot.autotrack(self.db, a)
            if a.cmd == "setup":
                return pilot.setup(self.db, a)
            return pilot.change(self.db, a, self.clock)

    def quote(self, model="A"):
        return self.act("quote", "Export", "--project", "store", "--host", "codex",
                        "--category", "feature", "--shape", "extend", "--model", model,
                        "--ordinary", "300", "--low", "5", "--mid", "20", "--high", "40",
                        "--budget", "30", "--done", "tests pass", "--risk", "pagination")

    def test_freezes_forecast_and_excludes_breaks(self):
        first = self.quote()
        key = first["id"]
        self.clock += 6000
        self.act("begin", key)
        self.clock += 600
        self.act("pause", key)
        self.clock += 3600
        self.act("resume", key)
        self.clock += 600
        self.act("checkpoint", key, "--remaining", "3", "--reason", "test failure")
        self.clock += 180
        result = self.act("close", key, "--outcome", "success", "--note", "suite passed")
        self.assertEqual((result["session_minutes"],result["wall_minutes"]),(23,83))
        shown = self.act("show", key)
        self.assertEqual(shown["task"]["forecast"]["minutes"], first["minutes"])
        self.assertEqual(shown["checkpoints"][0]["remaining"], 3)
        with self.assertRaises(ValueError):
            self.act("close", key, "--outcome", "success", "--note", "duplicate")
        other = self.quote("B")
        self.assertEqual(other["minutes"]["history"], 23)
        self.assertIsNone(other["minutes"]["model_history"])
        # No run on model B yet: the correction comes from every model, trusted less.
        self.assertEqual(other["correction_source"], "all models")
        self.assertAlmostEqual(other["minutes"]["adjusted"], 20 * (23 / 20) ** (1 / 3))
        self.assertIsNone(self.quote("unknown")["minutes"]["model_history"])
        next_run = self.quote()
        self.assertEqual(next_run["minutes"]["model_history"], 23)
        self.assertEqual(next_run["correction_source"], "same model")
        self.assertAlmostEqual(next_run["minutes"]["adjusted"], 20 * (23 / 20) ** (1 / 2))

    def finish(self, minutes, model="A"):
        key = self.quote(model)["id"]
        self.act("begin", key)
        self.clock += minutes * 60
        self.act("close", key, "--outcome", "success", "--note", "checks passed")

    def test_correction_moves_fast_on_agreeing_runs_and_scales_the_range(self):
        first = self.quote()
        self.assertEqual((first["correction_factor"], first["correction_source"]), (1.0, None))
        self.finish(5)  # a quarter of the 20-minute midpoint
        one = self.quote()
        self.assertAlmostEqual(one["minutes"]["adjusted"], 10)  # half way, in log terms
        self.assertAlmostEqual(one["planning_range_minutes"][0], 2.5)
        self.assertAlmostEqual(one["planning_range_minutes"][1], 20)
        self.finish(5)
        self.finish(5)
        three = self.quote()
        self.assertEqual(three["correction_observations"], 3)
        self.assertAlmostEqual(three["minutes"]["adjusted"], 20 * 0.25 ** 0.75)

    def test_range_widens_to_where_earlier_runs_landed(self):
        first = self.quote()
        self.assertEqual(first["planning_range_minutes"], [5, 40])  # nothing to go on: as given
        self.assertIsNone(first["earlier_runs_landed_at_share_of_midpoint"])
        self.finish(5)   # a quarter of the midpoint
        self.finish(60)  # three times the midpoint
        both = self.quote()
        factor = 0.75 ** (1 / 3)
        self.assertAlmostEqual(both["minutes"]["adjusted"], 20 * factor)
        self.assertEqual(both["earlier_runs_landed_at_share_of_midpoint"], [0.25, 3])
        low, high = both["planning_range_minutes"]
        self.assertAlmostEqual(low, 20 * 0.25 * 2 / 3)   # below the corrected low end
        self.assertAlmostEqual(high, 20 * 3 * 3 / 2)     # above the corrected high end
        self.assertAlmostEqual(both["inspected_range_corrected_minutes"][0], 5 * factor)
        self.assertLess(low, 5 * factor)
        self.assertGreater(high, 40 * factor)

    def test_range_only_widens_and_narrows_as_runs_agree(self):
        for _ in range(9):
            self.finish(20)  # every run lands on its midpoint
        steady = self.quote()
        self.assertAlmostEqual(steady["correction_factor"], 1)
        self.assertEqual(steady["planning_range_minutes"], [5, 40])  # the inspected range already covers it
        self.assertLessEqual(steady["planning_range_minutes"][0], steady["minutes"]["adjusted"])
        self.assertGreaterEqual(steady["planning_range_minutes"][1], steady["minutes"]["adjusted"])

    def test_week_says_which_side_the_range_missed_on(self):
        self.finish(2)    # under the 5-minute low end
        self.clock += 1
        self.act("recalibrate", "--note", "keep the next range as given")
        self.finish(50)   # over the 40-minute high end
        self.clock += 1
        self.act("recalibrate", "--note", "and the next")
        self.finish(20)
        self.assertEqual(self.act("week")["adjusted_range"],
                         dict(inside=1, verified=3, below=1, above=1))

    def test_same_model_runs_win_over_other_models(self):
        self.finish(5, "B")
        self.finish(5, "B")
        self.assertEqual(self.quote()["correction_source"], "all models")
        self.finish(40)
        mine = self.quote()
        self.assertEqual((mine["correction_source"], mine["correction_observations"]), ("same model", 1))
        self.assertAlmostEqual(mine["minutes"]["adjusted"], 20 * 2 ** 0.5)

    def test_work_of_another_shape_corrects_when_nothing_closer_exists(self):
        self.finish(5)
        other = self.act("quote", "New thing", "--project", "store", "--host", "codex",
                         "--category", "bug", "--shape", "new", "--model", "A",
                         "--ordinary", "300", "--low", "5", "--mid", "20", "--high", "40",
                         "--done", "tests pass", "--risk", "unknown")
        self.assertIsNone(other["minutes"]["history"])  # baselines stay like-for-like
        self.assertEqual(other["correction_source"], "any work on this host")
        self.assertAlmostEqual(other["minutes"]["adjusted"], 20 * 0.25 ** 0.25)
        elsewhere = self.act("quote", "New thing", "--project", "store", "--host", "claude-code",
                             "--category", "bug", "--shape", "new", "--model", "A",
                             "--ordinary", "300", "--low", "5", "--mid", "20", "--high", "40",
                             "--done", "tests pass", "--risk", "unknown")
        self.assertEqual(elsewhere["correction_factor"], 1.0)

    def test_recalibrate_drops_old_ratios_but_keeps_history(self):
        self.finish(5)
        with self.assertRaises(ValueError):
            self.act("recalibrate", "--note", " ")
        self.clock += 1
        result = self.act("recalibrate", "--note", "midpoints are now sized against logged tasks")
        self.assertEqual(result["successes_no_longer_used_for_correction"], 1)
        fresh = self.quote()
        self.assertEqual((fresh["minutes"]["adjusted"], fresh["correction_source"]), (20, None))
        self.assertEqual(fresh["minutes"]["history"], 5)
        self.assertEqual(fresh["basis"], "repo-informed judgment")
        self.clock += 1
        self.finish(10)
        later = self.quote()
        self.assertEqual(later["correction_observations"], 1)
        self.assertAlmostEqual(later["minutes"]["adjusted"], 20 * 0.5 ** 0.5)

    def test_close_with_actual_minutes_measured_outside_timer(self):
        key = self.quote()["id"]
        self.act("begin", key)
        self.clock += 6
        self.act("pause", key)
        self.clock += 1200
        with self.assertRaises(ValueError):
            self.act("close", key, "--outcome", "success", "--note", "x", "--actual-minutes", "25")
        result = self.act("close", key, "--outcome", "success", "--note", "done in session B",
                          "--actual-minutes", "16.5")
        self.assertEqual(result["session_minutes"], 16.5)
        self.assertTrue(result["measured_outside_timer"])
        shown = self.act("show", key)
        self.assertEqual(shown["status"], "success")
        self.assertIn("measured outside the timer", shown["task"]["verification"])
        self.assertEqual(self.quote()["model_setting_matches"], 1)

    def test_deadline_scoring_and_matched_cohorts(self):
        for outcome in ("success", "failed", "abandoned", "scope-changed", None):
            key = self.quote()["id"]
            self.act("begin", key)
            self.clock += (10 if outcome=="success" else 31)*60
            if outcome:
                self.act("close", key, "--outcome", outcome, "--note", "observed outcome")
        self.quote()  # a quote that did not start
        self.act("begin", self.quote()["id"])  # still within budget
        report = self.act("week")
        inspected = report["methods"]["inspected"]["method"]
        self.assertEqual(report["started"], 6)
        self.assertEqual((inspected["decisions"], inspected["false_fits"]), (4, 3))
        self.assertEqual(inspected["verified"], 1)
        self.assertEqual(report["methods"]["ordinary"]["method"]["false_overruns"], 1)
        paired = report["methods"]["model_history"]
        self.assertEqual(paired["method"]["decisions"], 3)
        self.assertEqual(paired["adjusted_on_same_tasks"]["verified"], 0)
        self.clock += 8*86400
        self.assertEqual(self.act("week")["started"], 0)

    def test_close_while_paused_and_failed_timing(self):
        key = self.quote()["id"]
        with self.assertRaises(ValueError):
            self.act("pause", key)
        self.act("begin", key)
        self.clock += 600
        self.act("pause", key)
        self.clock += 7200
        result = self.act("close", key, "--outcome", "abandoned", "--note", "stopped")
        self.assertEqual(result["session_minutes"], 10)
        self.assertIsNone(self.quote()["minutes"]["history"])

    def test_unreliable_timing_excluded_and_model_comparison_paired(self):
        key = self.quote()["id"]
        self.act("begin", key)
        self.clock += 5000
        self.act("close", key, "--outcome", "unmeasured", "--note", "missed pause")
        self.assertIsNone(self.quote()["minutes"]["history"])
        for model in ("A", "B", "A"):
            key = self.quote(model)["id"]
            self.act("begin", key)
            self.clock += 900
            self.act("close", key, "--outcome", "success", "--note", "checks passed")
        week = self.act("week")
        self.assertEqual(week["outcomes"]["unmeasured"], 1)
        paired = week["history_model_comparison_on_same_tasks"]
        self.assertEqual(paired["history"]["verified"], 1)
        self.assertEqual(paired["model_history"]["verified"], 1)
        self.assertEqual(week["methods"]["ordinary"]["method"]["decisions"], 3)

    def test_declined_quote_does_not_enter_week(self):
        key = self.quote()["id"]
        self.act("close", key, "--outcome", "abandoned", "--note", "declined")
        self.assertEqual(self.act("show", key)["status"], "abandoned")
        self.assertEqual(self.act("week")["started"], 0)

    def test_scope_change_before_begin_closes_the_quote_without_starting(self):
        key = self.quote()["id"]
        with self.assertRaises(ValueError):
            self.act("close", key, "--outcome", "success", "--note", "never started")
        result = self.act("close", key, "--outcome", "scope-changed", "--note", "scope grew before build")
        self.assertFalse(result["started"])
        self.assertEqual(self.act("show", key)["status"], "scope-changed")
        self.assertEqual(self.act("week")["started"], 0)
        self.assertIsNone(self.quote()["minutes"]["history"])

    def test_week_rows_name_the_project_and_work_shape(self):
        key = self.quote()["id"]
        self.act("begin", key)
        self.clock += 600
        self.act("close", key, "--outcome", "success", "--note", "checks passed")
        row = self.act("week")["tasks"][0]
        self.assertEqual((row["project"], row["category"], row["shape"]),
                         ("store", "feature", "extend"))

    def test_quote_carries_the_method_and_other_methods_do_not_correct(self):
        self.finish(10)
        self.assertEqual(self.quote()["correction_source"], "same model")
        self.assertEqual(self.act("week")["tasks"][0]["method"], pilot.METHOD)
        # A quote made under other sizing instructions, or before quotes were stamped,
        # still counts as history, but its ratio no longer corrects new midpoints.
        for earlier in (pilot.METHOD - 1, None):
            with self.db:
                self.db.execute("UPDATE eta_trial SET method=?", (earlier,))
            fresh = self.quote()
            self.assertEqual(fresh["method"], pilot.METHOD)
            self.assertIsNone(fresh["correction_source"])
            self.assertEqual((fresh["minutes"]["adjusted"], fresh["minutes"]["history"]), (20, 10))

    def test_export_is_numbers_and_settings_only(self):
        key = self.act("quote", "Secret client rebuild", "--project", "acme-payroll", "--host", "codex",
                       "--category", "feature", "--shape", "extend", "--model", "A",
                       "--ordinary", "300", "--low", "5", "--mid", "20", "--high", "40",
                       "--evidence", "orders route in the billing module",
                       "--done", "ledger test passes", "--risk", "tax rounding")["id"]
        self.act("begin", key)
        self.clock += 600
        self.act("close", key, "--outcome", "success", "--note", "checked against the ledger")
        self.act("close", self.quote()["id"], "--outcome", "abandoned", "--note", "declined by acme")
        still_open = self.quote()["id"]
        shared = self.act("export")
        text = json.dumps(shared)
        for private in ("Secret", "acme", "billing", "ledger", "rounding", "declined", key, still_open):
            self.assertNotIn(private, text)
        done, declined = shared["tasks"]
        self.assertEqual(shared["verified"], 1)
        self.assertEqual((done["session_minutes"], done["mid"], done["method"], done["outcome"], done["model"]),
                         (10, 20, pilot.METHOD, "success", "A"))
        self.assertEqual((declined["outcome"], declined["session_minutes"]), ("abandoned", None))
        # The same task keeps its key, so a second export can be counted once.
        self.assertEqual(done["key"], self.act("export")["tasks"][0]["key"])

    def test_history_from_before_the_stamp_is_upgraded_and_export_writes_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.sqlite3"
            old = sqlite3.connect(path)
            old.executescript(pilot.SCHEMA.replace(", method INTEGER, auto INTEGER NOT NULL DEFAULT 0", ""))
            old.execute("""INSERT INTO eta_trial (id,created,started,ended,outcome,verification,project,host,
                model,effort,category,shape,title,done,risk,ordinary,low,mid,high,forecast)
                VALUES ('abc',1,2,602,'success','ok','store','codex','A','unknown','feature','extend',
                'Old task','d','r',300,5,20,40,?)""", (json.dumps({"minutes": {"adjusted": 20}}),))
            old.commit()
            old.close()
            env = dict(os.environ, AGENT_ETA_DB=str(path))
            def run(*args):
                return json.loads(subprocess.check_output([sys.executable, str(SCRIPTS / "pilot.py"), *args],
                                                          cwd=tmp, env=env))
            quoted = run("quote", "New task", "--project", "store", "--host", "codex", "--model", "A",
                         "--category", "feature", "--shape", "extend", "--ordinary", "300",
                         "--low", "5", "--mid", "20", "--high", "40", "--done", "d", "--risk", "r")
            self.assertEqual((quoted["method"], quoted["minutes"]["history"]), (pilot.METHOD, 10))
            self.assertIsNone(quoted["correction_source"])
            target = Path(tmp) / "share.json"
            written = run("export", "--out", str(target))
            self.assertEqual((written["tasks"], written["verified"]), (1, 1))
            text = target.read_text(encoding="utf-8")
            self.assertNotIn("Old task", text)
            self.assertEqual((json.loads(text)["tasks"][0]["method"], json.loads(text)["tasks"][0]["auto"]),
                             (None, False))

    def test_autotrack_times_every_task_first_then_one_in_each_block(self):
        self.assertFalse(pilot.sample(self.db)["track"])  # off until switched on
        state = self.act("autotrack", "on", "--first", "2", "--then-every", "3")
        self.assertEqual((state["on"], state["phase"], state["timed"]), (True, "calibrating", 0))
        self.assertIn("pilot.py", state["hook_command"])
        self.assertTrue(pilot.sample(self.db)["track"])
        self.finish(10)
        self.assertTrue(pilot.sample(self.db)["track"])
        self.finish(10)
        # Two timed tasks on record: now one task in each block of three, at a position
        # drawn before the block starts.
        self.assertEqual(self.act("autotrack")["phase"], "sampling")
        picks = iter([1, 0, 2])
        with self.db:
            answers = [pilot.sample(self.db, pick=lambda n: next(picks))["track"] for _ in range(6)]
        self.assertEqual(answers, [False, True, False, True, False, False])
        # Ratios that no longer feed the correction do not count: every task again.
        self.clock += 1
        self.act("recalibrate", "--note", "new sizing rule")
        self.assertEqual(self.act("autotrack")["phase"], "calibrating")
        self.act("autotrack", "off")
        self.assertFalse(pilot.sample(self.db)["track"])
        self.assertEqual(pilot.hook_text(self.db), "")

    def test_hook_line_follows_the_phase(self):
        self.act("autotrack", "on", "--first", "1")
        calibrating = pilot.hook_text(self.db)
        self.assertTrue(calibrating.startswith("[agent-eta] "))
        self.assertIn("calibrating: 0 of 1", calibrating)
        self.assertIn("SKILL.md", calibrating)
        self.assertNotIn(" sample`", calibrating)
        self.finish(10)
        self.assertIn("pilot.py sample`", pilot.hook_text(self.db))

    def test_auto_flag_is_recorded_and_stale_auto_tasks_are_closed(self):
        def auto_quote():
            return self.act("quote", "Export", "--project", "store", "--host", "codex", "--auto",
                            "--category", "feature", "--shape", "extend", "--model", "A",
                            "--ordinary", "300", "--low", "5", "--mid", "20", "--high", "40",
                            "--done", "tests pass", "--risk", "pagination")
        running, quoted, kept = auto_quote(), auto_quote()["id"], auto_quote()["id"]
        self.assertTrue(running["auto"])
        by_hand = self.quote()["id"]
        self.assertFalse(self.act("show", by_hand)["task"]["auto"])
        for key in (running["id"], kept, by_hand):
            self.act("begin", key)
        self.assertEqual(pilot.sweep(self.db, self.clock + 23 * 3600), [])
        self.clock += 25 * 3600
        with self.db:
            closed = pilot.sweep(self.db, self.clock, skip=kept)
        self.assertEqual({(c["id"], c["outcome"]) for c in closed},
                         {(running["id"], "unmeasured"), (quoted, "abandoned")})
        # The task being acted on and the task tracked by hand are left alone.
        self.assertEqual(self.act("close", kept, "--outcome", "success", "--note", "ok")["outcome"], "success")
        self.assertEqual(self.act("show", by_hand)["status"], "running")
        week = self.act("week", "--days", "30")
        self.assertEqual(week["auto_tracked"], 2)
        self.assertEqual({t["id"]: t["auto"] for t in week["tasks"]}[by_hand], False)
        self.assertEqual(sum(t["auto"] for t in self.act("export")["tasks"]), 3)

    def test_hook_command_never_fails_and_prints_only_when_tracking_is_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.sqlite3"
            env = dict(os.environ, AGENT_ETA_DB=str(path))
            def run(*args):
                done = subprocess.run([sys.executable, str(SCRIPTS / "pilot.py"), *args], cwd=tmp, env=env,
                                      input="{}", capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                return done.stdout
            self.assertEqual(run("hook"), "")
            self.assertFalse(path.exists())  # the hook never creates a history file
            path.write_text("not a database")
            self.assertEqual(run("hook"), "")
            path.unlink()
            self.assertFalse(json.loads(run("autotrack"))["on"])
            self.assertEqual(run("hook"), "")
            self.assertTrue(json.loads(run("autotrack", "on"))["on"])
            out = json.loads(run("hook"))["hookSpecificOutput"]
            self.assertEqual(out["hookEventName"], "UserPromptSubmit")
            self.assertIn("[agent-eta] Automatic tracking is on (calibrating: 0 of 20", out["additionalContext"])
            self.assertTrue(json.loads(run("sample"))["track"])

    def run_setup(self, *args):
        a = self.parser.parse_args(("setup",) + args)
        with self.db:
            return pilot.setup(self.db, a)

    def setup_home(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(home, ignore_errors=True))
        env = {"CLAUDE_CONFIG_DIR": str(home / "claude"), "CODEX_HOME": str(home / "codex"), "HOME": str(home)}
        patcher = unittest.mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        return home / "claude", home / "codex"

    def test_setup_adds_the_claude_hook_and_keeps_other_settings(self):
        claude, _ = self.setup_home()
        claude.mkdir()
        other = {"type": "command", "command": "echo other"}
        (claude / "settings.json").write_text(json.dumps(
            {"model": "x", "hooks": {"UserPromptSubmit": [{"hooks": [other]}], "Stop": [{"hooks": [other]}]}}))
        result = self.run_setup("--host", "claude-code", "--first", "10")
        self.assertTrue(result["autotrack"]["on"])
        self.assertEqual(result["autotrack"]["first"], 10)
        self.assertEqual(result["hosts"][0]["state"], "hook added")
        settings = json.loads((claude / "settings.json").read_text())
        self.assertEqual(settings["model"], "x")
        self.assertIn("Stop", settings["hooks"])
        entries = settings["hooks"]["UserPromptSubmit"]
        self.assertEqual(entries[0]["hooks"][0], other)
        self.assertEqual(entries[1]["hooks"][0]["command"], pilot.hook_command())
        self.assertTrue((claude / "settings.json.agent-eta-backup").is_file())
        again = self.run_setup("--host", "claude-code")
        self.assertFalse(again["hosts"][0]["changed"])
        self.assertEqual(len(json.loads((claude / "settings.json").read_text())["hooks"]["UserPromptSubmit"]), 2)

    def test_setup_replaces_an_old_hook_path_and_remove_undoes_it(self):
        claude, _ = self.setup_home()
        claude.mkdir()
        old = {"hooks": [{"type": "command", "command": "python3 ~/old/Agent-eta/scripts/pilot.py hook"}]}
        (claude / "settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [old]}}))
        self.assertEqual(self.run_setup("--host", "claude-code")["hosts"][0]["state"], "hook updated")
        entries = json.loads((claude / "settings.json").read_text())["hooks"]["UserPromptSubmit"]
        self.assertEqual([e["hooks"][0]["command"] for e in entries], [pilot.hook_command()])
        removed = self.run_setup("--host", "claude-code", "--remove")
        self.assertEqual(removed["hosts"][0]["state"], "hook removed")
        self.assertFalse(removed["autotrack"]["on"])
        self.assertEqual(json.loads((claude / "settings.json").read_text()), {})

    def test_setup_leaves_settings_it_cannot_read_alone(self):
        claude, _ = self.setup_home()
        claude.mkdir()
        (claude / "settings.json").write_text("{ // a comment\n}")
        result = self.run_setup("--host", "claude-code")
        self.assertIn("error", result["hosts"][0])
        self.assertEqual((claude / "settings.json").read_text(), "{ // a comment\n}")

    def test_setup_writes_one_codex_block_and_dry_run_writes_nothing(self):
        _, codex = self.setup_home()
        codex.mkdir()
        (codex / "AGENTS.md").write_text("Be brief.\n")
        dry = self.run_setup("--host", "codex", "--dry-run")
        self.assertTrue(dry["hosts"][0]["changed"])
        self.assertEqual((codex / "AGENTS.md").read_text(), "Be brief.\n")
        self.assertFalse(pilot.autotrack_state(self.db)["on"])
        self.run_setup("--host", "codex")
        self.run_setup("--host", "codex")
        text = (codex / "AGENTS.md").read_text()
        self.assertTrue(text.startswith("Be brief.\n\n"))
        self.assertEqual(text.count(pilot.CODEX_BEGIN), 1)
        self.assertIn("sample", text)
        self.run_setup("--host", "codex", "--remove")
        self.assertEqual((codex / "AGENTS.md").read_text(), "Be brief.\n")

    def test_setup_picks_hosts_found_on_the_machine(self):
        claude, codex = self.setup_home()
        self.assertEqual(pilot.setup_hosts("auto"), [])
        codex.mkdir()
        self.assertEqual(pilot.setup_hosts("auto"), ["codex"])
        claude.mkdir()
        self.assertEqual(pilot.setup_hosts("auto"), ["claude-code", "codex"])
        with self.assertRaises(ValueError):
            os.environ["CLAUDE_CONFIG_DIR"] = str(claude / "missing")
            os.environ["CODEX_HOME"] = str(codex / "missing")
            self.run_setup()

    def test_setup_configures_every_agent_found_and_lists_the_rest(self):
        claude, codex = self.setup_home()
        own = codex / "skills" / "agent-eta" / "scripts"
        own.mkdir(parents=True)
        (own / "pilot.py").write_text("")
        claude.mkdir()
        (claude.parent / ".cursor").mkdir()
        result = self.run_setup()
        self.assertEqual([h["host"] for h in result["hosts"]], ["claude-code", "codex"])
        self.assertIn(str((own / "pilot.py").resolve()), (codex / "AGENTS.md").read_text())
        command = json.loads((claude / "settings.json").read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        self.assertEqual(command["command"], pilot.hook_command())
        self.assertEqual(result["not_set_up"]["agents"], ["Cursor"])
        self.assertTrue(result["what_to_expect"])
        self.assertNotIn("not_set_up", self.run_setup("--remove"))

    def test_first_quote_offers_setup_once_while_tracking_is_off(self):
        self.assertIn("setup_offer", self.quote())
        self.assertNotIn("setup_offer", self.quote())
        fresh = sqlite3.connect(":memory:")
        fresh.row_factory = sqlite3.Row
        fresh.executescript(pilot.SCHEMA)
        self.db = fresh
        self.act("autotrack", "on")
        self.assertNotIn("setup_offer", self.quote())

    def finish_one(self):
        key = self.quote()["id"]
        self.act("begin", key)
        self.clock += 600
        return self.act("close", key, "--outcome", "success", "--note", "ok")

    def test_close_says_a_review_is_due_until_one_is_run(self):
        for _ in range(4):
            self.assertNotIn("review_due", self.finish_one())
        self.clock += 7 * 86400
        due = self.finish_one()["review_due"]
        self.assertEqual(due["verified_since"], 5)
        self.act("week", "--days", "90")
        self.assertIn("review_due", self.finish_one())
        self.act("week", "--review")
        self.assertNotIn("review_due", self.finish_one())
        for _ in range(5):
            self.finish_one()
        self.clock += 7 * 86400
        self.assertIn("review_due", self.finish_one())

    def plugin_copy(self, claude):
        root = claude / "skills" / "agent-eta"
        (root / "scripts").mkdir(parents=True)
        (root / ".claude-plugin").mkdir()
        (root / ".claude-plugin" / "plugin.json").write_text("{}")
        script = root / "scripts" / "pilot.py"
        script.write_text("")
        return script

    def test_a_plugin_install_tracks_from_the_start_and_says_what_to_expect(self):
        claude, _ = self.setup_home()
        script = self.plugin_copy(claude)
        self.assertTrue(pilot.plugin_install(script))
        self.assertFalse(pilot.plugin_install())
        with unittest.mock.patch.object(pilot, "plugin_install", return_value=True):
            self.assertTrue(pilot.autotrack_state(self.db)["on"])
            first = self.quote()
            self.assertIn("first_run", first)
            self.assertNotIn("setup_offer", first)
            self.assertNotIn("first_run", self.quote())
            self.act("autotrack", "off")
            self.assertFalse(pilot.autotrack_state(self.db)["on"])

    def test_plugin_hook_speaks_before_any_history_exists(self):
        missing = Path(tempfile.mkdtemp()) / "none.sqlite3"
        out = io.StringIO()
        with unittest.mock.patch.object(pilot, "plugin_install", return_value=True), \
                contextlib.redirect_stdout(out):
            pilot.run_hook(missing)
        self.assertIn("calibrating: 0 of 20", out.getvalue())
        self.assertFalse(missing.exists())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pilot.run_hook(missing)
        self.assertEqual(out.getvalue(), "")

    def test_setup_leaves_the_hook_to_the_plugin(self):
        claude, _ = self.setup_home()
        self.plugin_copy(claude)
        old = {"hooks": [{"type": "command", "command": "python3 ~/.claude/skills/agent-eta/scripts/pilot.py hook"}]}
        (claude / "settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [old]}}))
        result = self.run_setup("--host", "claude-code")
        self.assertEqual(result["hosts"][0]["state"], "settings hook removed: the plugin brings its own")
        self.assertEqual(json.loads((claude / "settings.json").read_text()), {})
        self.assertEqual(self.run_setup("--host", "claude-code")["hosts"][0]["state"], "hook comes with the plugin")

    def test_a_marketplace_install_is_seen_from_any_copy(self):
        claude, _ = self.setup_home()
        (claude / "plugins").mkdir(parents=True)
        (claude / "plugins" / "installed_plugins.json").write_text(
            json.dumps({"version": 2, "plugins": {"agent-eta@agent-eta": [{}]}}))
        self.assertTrue(pilot.claude_plugin_installed())

    def test_plugin_manifests_agree_and_point_at_real_files(self):
        root = Path(pilot.__file__).resolve().parents[1]
        plugin = json.loads((root / ".claude-plugin" / "plugin.json").read_text())
        market = json.loads((root / ".claude-plugin" / "marketplace.json").read_text())
        entry = next(p for p in market["plugins"] if p["name"] == plugin["name"])
        self.assertEqual(entry["version"], plugin["version"])
        self.assertEqual(entry["source"], "./")
        self.assertTrue((root / "SKILL.md").is_file())
        hooks = json.loads((root / "hooks" / "hooks.json").read_text())
        command = hooks["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/scripts/pilot.py", command)

    def test_welcome_speaks_once_and_only_while_tracking(self):
        path = Path(tempfile.mkdtemp()) / "w.sqlite3"
        def run():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                pilot.run_welcome(path)
            return out.getvalue()
        self.assertEqual(run(), "")  # tracking off: nothing, and nothing remembered
        with unittest.mock.patch.object(pilot, "plugin_install", return_value=True):
            said = json.loads(run())
            self.assertIn("next 20 coding tasks, then one in 5", said["systemMessage"])
            self.assertEqual(said["hookSpecificOutput"]["hookEventName"], "SessionStart")
            self.assertEqual(run(), "")

    def test_setup_counts_as_the_welcome(self):
        claude, _ = self.setup_home()
        self.run_setup("--host", "claude-code")
        self.assertEqual(pilot.meta(self.db, "welcomed"), "yes")

    def test_installed_entrypoint_and_legacy_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, AGENT_ETA_DB=str(Path(tmp) / "history.sqlite3"))
            def run(script, *args):
                output = subprocess.check_output([sys.executable,str(SCRIPTS/script),*args],
                                                 cwd=tmp,env=env)
                return json.loads(output)
            empty = run("pilot.py","calibration")
            self.assertEqual((empty["exists"], empty["notes"]), (False, None))
            self.assertEqual(Path(empty["path"]), Path(tmp) / "calibration.md")
            Path(empty["path"]).write_text("Midpoints ran high.\n", encoding="utf-8")
            self.assertEqual(run("pilot.py","calibration")["notes"], "Midpoints ran high.\n")
            task = run("eta.py","start","existing timer")
            self.assertEqual(run("pilot.py","week")["started"],0)
            self.assertEqual(run("eta.py","finish",task["id"])["outcome"],"success")
            self.assertEqual(run("pilot.py","open"),[])


if __name__ == "__main__":
    unittest.main()
