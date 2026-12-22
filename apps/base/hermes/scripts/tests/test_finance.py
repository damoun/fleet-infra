from fake import ScriptTest, eur, mollie_page

PATH = "/v2/balances/primary/transactions"


def item(number, kind, initial, deductions=None, result=None, created="2026-12-15"):
    return {
        "id": f"baltr_{number}",
        "type": kind,
        "createdAt": f"{created}T12:00:00+00:00",
        "initialAmount": eur(initial),
        "deductions": eur(deductions) if deductions else None,
        "resultAmount": eur(result or initial),
    }


class FinanceTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env.update(MOLLIE_API_URL=self.url, MOLLIE_TOKEN="dummy")

    def test_totals_across_pages(self):
        payment = item(1, "payment", "10.00", "-0.29", "9.71")
        pages = {
            None: mollie_page(
                "balance_transactions",
                [payment, item(2, "refund", "-4.00")],
                f"{self.url}{PATH}?from=baltr_3",
            ),
            "baltr_3": mollie_page(
                "balance_transactions",
                [
                    payment,  # repeated across pages, counted once
                    item(3, "payment", "20.00", "-0.29", "19.71"),
                    item(4, "failed-payment-fee", "-0.50"),
                    item(5, "outgoing-transfer", "-20.00"),
                    item(6, "payment", "99.00", created="2026-11-30"),
                    # 1 January in Amsterdam, though still December in UTC.
                    {**item(7, "payment", "99.00"), "createdAt": "2026-12-31T23:30:00+00:00"},
                ],
            ),
        }
        self.routes[PATH] = lambda q, b: pages[q.get("from")]
        out = self.run_script("finance_monthly.py")
        self.assertIn("Mollie 2026-12 (EUR)", out)
        self.assertIn("| Payments | 2 | 30.00 |", out)
        self.assertIn("PayPal payments are not in these figures", out)
        self.assertIn("| Refunds | 1 | -4.00 |", out)
        self.assertIn("| Fees | | -1.08 |", out)
        self.assertIn("| Net | | 24.92 |", out)
        self.assertIn("outgoing-transfer: -20.00", out)

    def test_an_api_error_is_not_a_zero_month(self):
        self.routes[PATH] = lambda q, b: (401, {"title": "Unauthorized"})
        self.assertIn("HTTP 401", self.run_script("finance_monthly.py", code=1))
