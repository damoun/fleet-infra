from fake import ScriptTest, eur, mollie_page


def item(number, amount, day="2026-12-15T12:00:00+00:00", status="paid", stamp="createdAt"):
    return {"id": str(number), "amount": eur(amount), "status": status, stamp: day}


class FinanceTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env.update(MOLLIE_API_URL=self.url, MOLLIE_TOKEN="dummy")
        for kind in ("payments", "refunds", "chargebacks"):
            self.routes[f"/v2/{kind}"] = lambda q, b, kind=kind: mollie_page(kind, [])

    def test_totals_across_pages(self):
        first = item(1, "10.00", stamp="paidAt")
        pages = {
            None: mollie_page("payments", [first], f"{self.url}/v2/payments?from=2"),
            "2": mollie_page(
                "payments",
                [
                    first,  # repeated across pages, counted once
                    item(2, "20.00", stamp="paidAt"),
                    item(3, "99.00", "2026-11-30T12:00:00+00:00", stamp="paidAt"),
                    # 1 January in Amsterdam, though still December in UTC.
                    item(4, "99.00", "2026-12-31T23:30:00+00:00", stamp="paidAt"),
                    item(5, "99.00", status="expired"),  # never paid
                ],
            ),
        }
        self.routes["/v2/payments"] = lambda q, b: pages[q.get("from")]
        refunds = [item(1, "4.00", status="refunded"), item(2, "9.00", status="failed")]
        self.routes["/v2/refunds"] = lambda q, b: mollie_page("refunds", refunds)
        self.routes["/v2/chargebacks"] = lambda q, b: mollie_page(
            "chargebacks", [item(1, "1.00"), {**item(2, "50.00"), "reversedAt": "2026-12-20T12:00:00+00:00"}]
        )
        out = self.run_script("finance_monthly.py")
        self.assertIn("Mollie 2026-12 (EUR)", out)
        self.assertIn("| Payments | 2 | 30.00 |", out)
        self.assertIn("| Refunds | 1 | -4.00 |", out)
        self.assertIn("| Chargebacks | 1 | -1.00 |", out)
        self.assertIn("| Net | | 25.00 |", out)
        self.assertIn("PayPal payments are not in these figures", out)

    def test_other_currencies_count_as_settled(self):
        dollars = {**item(1, "11.00", stamp="paidAt"), "settlementAmount": eur("10.00")}
        dollars["amount"] = {"currency": "USD", "value": "11.00"}
        back = {**item(1, "11.00", status="refunded"), "settlementAmount": eur("-10.00")}
        self.routes["/v2/payments"] = lambda q, b: mollie_page("payments", [dollars])
        self.routes["/v2/refunds"] = lambda q, b: mollie_page("refunds", [back])
        out = self.run_script("finance_monthly.py")
        self.assertIn("Mollie 2026-12 (EUR)", out)
        self.assertIn("| Payments | 1 | 10.00 |", out)
        self.assertIn("| Refunds | 1 | -10.00 |", out)

    def test_a_month_without_payments(self):
        out = self.run_script("finance_monthly.py")
        self.assertIn("| Payments | 0 | 0.00 |", out)
        self.assertIn("| Refunds | 0 | 0.00 |", out)

    def test_an_api_error_is_not_a_zero_month(self):
        self.routes["/v2/refunds"] = lambda q, b: (401, {"title": "Unauthorized"})
        self.assertIn("HTTP 401", self.run_script("finance_monthly.py", code=1))
