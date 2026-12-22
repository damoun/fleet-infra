import unittest

from fake import ScriptTest

SITE = "/webmasters/v3/sites/sc-domain%3Aexample.invalid/searchAnalytics/query"


class GrowthTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env.update(
            GSC_API_URL=self.url,
            GSC_TOKEN="dummy",
            GSC_SITE="sc-domain:example.invalid",
            CF_API_URL=f"{self.url}/cf",
            CF_ANALYTICS_TOKEN="dummy",
            CF_ZONE_ID="zone",
            CF_HOSTS="www.example.invalid",
        )
        self.clicks = 100
        self.routes.update({SITE: self.search, "/cf": self.traffic})

    def search(self, query, body):
        key = ["example query"] if body["dimensions"] else []
        row = {"keys": key, "clicks": self.clicks, "impressions": 2000, "position": 7.44}
        return {"rows": [row]}

    def traffic(self, query, body):
        def group(name):
            return {"sum": {"visits": 40}, "dimensions": {"name": name}}

        zone = {
            "total": [{"sum": {"visits": 500}}],
            "countries": [group("NL")],
            "pages": [group("/pricing")],
        }
        return {"data": {"viewer": {"zones": [zone]}}}

    def test_reports_then_skips_until_something_moves(self):
        first = self.run_script("growth_weekly.py")
        for part in ("| clicks | 100 | 100 |", "example query: 100, 7.4", "/pricing: 40"):
            self.assertIn(part, first)
        second = self.run_script("growth_weekly.py")
        self.assertIn("Little changed", second)
        self.assertTrue(second.strip().endswith('{"wakeAgent": false}'))
        self.clicks = 120
        self.assertIn("| clicks | 120 |", self.run_script("growth_weekly.py"))

    def test_a_failed_script_run_does_not_hide_a_failed_model_run(self):
        self.run_script("growth_weekly.py")
        self.clicks = 120
        self.run_script("growth_weekly.py")
        self.job_status("growth_weekly.py", "error")
        self.routes[SITE] = lambda q, b: (500, {}, {})
        self.run_script("growth_weekly.py", code=1)
        self.routes[SITE] = self.search
        self.job_status("growth_weekly.py", "ok")
        self.assertIn("| clicks | 120 |", self.run_script("growth_weekly.py"))

    def test_an_api_error_is_not_a_quiet_week(self):
        self.routes[SITE] = lambda q, b: (500, {}, {})
        self.assertIn("HTTP 500", self.run_script("growth_weekly.py", code=1))
        self.assertFalse((self.home / "script-state").exists())


if __name__ == "__main__":
    unittest.main()
