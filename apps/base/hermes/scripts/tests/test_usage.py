import sqlite3
from contextlib import closing
from datetime import datetime

from fake import ScriptTest

NOW = datetime.fromisoformat(ScriptTest.now).timestamp()


class UsageTest(ScriptTest):
    def record(self, directory, session, tokens, cost, age_days=1, status="estimated", title=None):
        directory.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(directory / "state.db")) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS session_model_usage (session_id, model,"
                " billing_provider, billing_base_url, billing_mode, task,"
                " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,"
                " estimated_cost_usd, actual_cost_usd, cost_status, first_seen,"
                " PRIMARY KEY (session_id, model))"
            )
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id PRIMARY KEY, source, title)")
            db.execute(
                "INSERT OR REPLACE INTO sessions VALUES (?, ?, ?)",
                (session, "cron" if title else "local", title or "a private title"),
            )
            db.execute(
                "INSERT OR REPLACE INTO session_model_usage VALUES"
                " (?, 'm', '', '', '', '', ?, 10, 0, 0, ?, 0, ?, ?)",
                (session, tokens, cost, status, NOW - age_days * 86400),
            )

    def test_reports_each_month_once(self):
        bot = self.home / "profiles" / "vexa"
        self.record(self.home, "old", 9000, 9.0, age_days=40)
        self.record(self.home, "a", 1000, 0.5)
        self.record(bot, "b", 2000, 0.0, status="unknown")
        first = self.run_script("usage_monthly.py")
        self.assertIn("| default | 1,000 | 10 | 0 | 0 | 0.50 |", first)
        self.assertIn("| vexa | 2,000 | 10 | 0 | 0 | 0.00 (some unpriced) |", first)

        # Only the growth of a long session counts. Asking twice in the same
        # month gives the same answer.
        self.record(self.home, "old", 9100, 9.25, age_days=40)
        for _ in range(2):
            self.assertIn("| default | 100 | 0 | 0 | 0 | 0.25 |", self.run_script("usage_monthly.py"))

        self.env["JOBS_NOW"] = "2027-02-01T08:30:00+01:00"
        self.assertIn("| default | 100 |", self.run_script("usage_monthly.py"))
        self.assertEqual(self.run_script("usage_monthly.py"), "")

        # A report that never arrived is sent again.
        self.job_status("usage_monthly.py", "delivery_failed")
        self.assertIn("| default | 100 |", self.run_script("usage_monthly.py"))

    def test_groups_the_biggest_uses(self):
        self.record(self.home, "a", 1000, 0.5, title="@news · Jan 08 07:00")
        self.record(self.home, "b", 2000, 0.25, title="@news · Jan 09 07:00")
        self.record(self.home, "c", 5000, 1.0)
        report = self.run_script("usage_monthly.py")
        self.assertIn("| default | job (at)news | m | 2 | 3,000 | 20 | 0.75 |", report)
        self.assertLess(report.index("| chat |"), report.index("| job (at)news |"))
        self.assertNotIn("private", report)

    def test_no_database_is_a_failure(self):
        self.run_script("usage_monthly.py", code=1)
