import json

from fake import ScriptTest, eur, mollie_page

VAT_ID = "DE999999999"


class BtwTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env.update(
            PAYMENTER_URL=self.url,
            PAYMENTER_TOKEN="dummy",
            MOLLIE_API_URL=self.url,
            MOLLIE_TOKEN="dummy",
            MOLLIE_PROFILE_ID="pfl_test",
        )
        self.users = {"1": {"country": "Netherlands"}}
        self.invoices, self.items = [], []
        self.payments, self.refunds, self.chargebacks, self.fees = [], [], [], []
        self.routes.update(
            {
                "/api/v1/admin/users": self.user_page,
                "/api/v1/admin/invoices": self.invoice_page,
                "/v2/payments": lambda q, b: mollie_page("payments", self.payments),
                "/v2/refunds": lambda q, b: mollie_page("refunds", self.refunds),
                "/v2/chargebacks": lambda q, b: mollie_page("chargebacks", self.chargebacks),
                "/v2/invoices": lambda q, b: mollie_page("invoices", self.fees),
            }
        )

    def user_page(self, query, body):
        data = [{"id": i, "meta": {"properties": p}} for i, p in self.users.items()]
        return {"data": data, "links": {"next": None}}

    def invoice_page(self, query, body):
        """Two invoices a page."""
        page = int(query["page"])
        chunk = self.invoices[(page - 1) * 2 : page * 2]
        more = len(self.invoices) > page * 2
        ids = {i["id"] for i in chunk}
        return {
            "data": chunk,
            "included": [item for owner, item in self.items if owner in ids],
            "links": {"next": "more" if more else None},
        }

    def sale(self, price, user="1", day="2026-11-05", status="paid", pay=True, ref="Service", paid_on=None):
        number = str(len(self.invoices) + 1)
        self.items.append(
            (
                number,
                {
                    "type": "invoice_items",
                    "id": number,
                    "attributes": {
                        "price": price,
                        "quantity": 1,
                        "reference_type": f"App\\Models\\{ref}",
                    },
                },
            )
        )
        self.invoices.append(
            {
                "id": number,
                "attributes": {
                    "status": status,
                    "currency_code": "EUR",
                    "created_at": f"{day}T10:00:00.000000Z",
                    "updated_at": f"{paid_on or day}T10:00:00.000000Z",
                },
                "relationships": {
                    "items": {"data": [{"type": "invoice_items", "id": number}]},
                    "user": {"data": {"type": "users", "id": user}},
                },
            }
        )
        if pay and status == "paid":
            self.payments.append(
                {
                    "id": f"tr_{number}",
                    "status": "paid",
                    "paidAt": f"{paid_on or day}T10:05:00+00:00",
                    "amount": eur(price),
                    "metadata": {"invoice_id": int(number)},
                }
            )
        return number

    def refund(self, invoice, amount):
        self.refunds.append(
            {
                "id": f"re_{invoice}",
                "status": "refunded",
                "paymentId": f"tr_{invoice}",
                "createdAt": "2026-12-01T10:00:00+00:00",
                "amount": eur(amount),
            }
        )

    def pay_again(self, invoice, amount, day="2026-11-05"):
        self.payments.append(
            {
                "id": f"tr_{invoice}b",
                "status": "paid",
                "paidAt": f"{day}T11:00:00+00:00",
                "amount": eur(amount),
                "metadata": {"invoice_id": int(invoice)},
            }
        )

    def purchases(self, *invoices, corrections=(), refunds=()):
        path = self.home / "btw" / "2026-Q4.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "invoices": list(invoices),
                    "corrections": list(corrections),
                    "refunds": list(refunds),
                }
            )
        )

    def hetzner(self, month, **changes):
        return {
            "supplier": "Hetzner",
            "number": f"H-{month}",
            "date": f"2026-{month:02}-02",
            "service_month": f"2026-{month:02}",
            "supplier_country": "DE",
            "treatment": "reverse_charge",
            "currency": "EUR",
            "net": "100.00",
            "vat": "0.00",
            **changes,
        }

    def quarter(self):
        return [self.hetzner(month) for month in (10, 11, 12)]

    def report(self, *args):
        return self.run_script("btw_quarterly.py", *args)

    def row(self, out, rubriek):
        return next(line for line in out.splitlines() if line.startswith(f"| {rubriek} "))

    def test_figures_and_rounding(self):
        self.users["2"] = {"country": "Germany", "vat_id": VAT_ID}
        self.sale("121.00")
        self.sale("12.34")  # BTW 2.14, net 10.20
        self.sale("50.90", user="2")
        self.fees = [
            {
                "reference": "M-1",
                "id": "inv_new",
                "issuedAt": "2026-10-03",
                "netAmount": eur("10.00"),
                "vatAmount": eur("2.10"),
            },
            {"id": "inv_old", "reference": "M-old", "issuedAt": "2026-09-03"},
        ]
        self.purchases(*self.quarter())
        out = self.report()
        self.assertIn("31 January 2027", out)
        self.assertEqual(self.row(out, "1a"), "| 1a | 110 | 23 |")  # 110.20, 23.14
        self.assertEqual(self.row(out, "3b"), "| 3b | 50 (provisional) |  |")
        self.assertEqual(self.row(out, "4b"), "| 4b | 300 | 63 |")
        self.assertEqual(self.row(out, "5b"), "| 5b |  | 66 |")  # 65.10 up
        self.assertEqual(self.row(out, "5a owed"), "| 5a owed | | 86 |")
        self.assertEqual(self.row(out, "To pay"), "| To pay (5a - 5b) | | 20 |")
        self.assertIn(VAT_ID, out)
        self.assertNotIn("MISSING", out)
        self.assertIn("pfl_test", str(self.server.requests))

    def test_an_empty_quarter_is_a_nil_return(self):
        self.purchases()
        self.env["BTW_MONTHLY_SUPPLIERS"] = ","
        out = self.report()
        self.assertIn("file a nil return", out)
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")

    def test_without_purchases_4b_and_5b_are_pending_not_zero(self):
        self.sale("121.00")
        out = self.report()
        self.assertIn("PURCHASES NOT ENTERED", out)
        self.assertEqual(self.row(out, "5b"), "| 5b | pending | pending |")
        self.assertNotIn("To pay", out)

    def test_refunds_come_off_and_are_flagged(self):
        number = self.sale("121.00")
        self.sale("121.00")
        self.refund(number, "121.00")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn("Confirm a credit note", out)

    def test_a_sale_outside_mollie_is_counted_and_flagged(self):
        self.sale("121.00", pay=False)
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn("not paid through Mollie (PayPal or credit): invoices 1.", out)

    def test_a_paypal_refund_from_the_file_comes_off(self):
        self.sale("121.00", pay=False)
        self.sale("121.00", pay=False)
        self.purchases(refunds=[{"invoice": 1, "date": "2026-12-03", "amount": "60.50"}])
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 150 | 31 |")  # 31.50 down
        self.assertIn("refund of 60.50 on invoice 1", out)

    def test_refunds_from_the_file_that_cannot_be_right_are_not_taken_off(self):
        self.sale("121.00", pay=False)
        self.sale("121.00")
        day = "2026-12-03"
        self.purchases(
            refunds=[
                {"invoice": "1", "date": day, "amount": "121.01"},
                {"invoice": "2", "date": day, "amount": "10.00"},
                {"invoice": "9", "date": day, "amount": "10.00"},
                {"invoice": "1", "date": "2027-01-03", "amount": "10.00"},
            ]
        )
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 200 | 42 |")
        for why in (
            "more than the invoice", "Mollie, which reports", "no paid invoice",
            "not made in this quarter",
        ):  # fmt: skip
            self.assertIn(why, out)

    def test_a_negative_refund_fails(self):
        self.purchases(refunds=[{"invoice": "1", "date": "2026-12-03", "amount": "-5"}])
        self.run_script("btw_quarterly.py", code=1)

    def test_missing_mollie_fee_invoices_are_called_out(self):
        self.sale("121.00")
        bill = self.hetzner(10, supplier="Mollie", number="M-9", supplier_country="NL",
                            treatment="dutch_vat", net="10.00", vat="2.10")  # fmt: skip
        self.purchases(bill)
        self.env["BTW_MONTHLY_SUPPLIERS"] = ","
        out = self.report()
        self.assertIn("no invoice for its own fees", out)
        self.assertEqual(self.row(out, "5b"), "| 5b |  | 3 |")  # 2.10 up

    def test_a_refund_of_an_uncounted_sale_is_not_taken_off(self):
        number = self.sale("121.00", status="cancelled")
        self.refund(number, "121.00")
        self.assertEqual(self.row(self.report(), "1a"), "| 1a | 0 | 0 |")

    def test_an_earlier_invoice_paid_this_quarter_is_listed(self):
        by_mollie = self.sale("121.00", day="2026-09-28", paid_on="2026-10-12")
        by_other = self.sale("60.50", day="2026-09-29", paid_on="2026-10-13", pay=False)
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")
        for number, amount, dated, paid in (
            (by_mollie, "121.00", "2026-09-28", "2026-10-12"),
            (by_other, "60.50", "2026-09-29", "2026-10-13"),
        ):
            self.assertIn(
                f"invoice {number}, {amount} incl., dated {dated}, paid {paid}: "
                "belongs to 2026-Q3",
                out,
            )

    def test_an_invoice_paid_after_the_quarter_is_counted_and_listed(self):
        number = self.sale("121.00", day="2026-12-28", paid_on="2027-01-05")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn(f"invoice {number}, 121.00 incl., dated 2026-12-28, paid 2027-01-05", out)

    def test_a_refund_of_a_sale_paid_late_is_not_taken_off(self):
        number = self.sale("121.00", day="2026-09-28", paid_on="2026-10-12")
        self.refund(number, "121.00")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")
        self.assertIn("only take it off", out)

    def test_a_later_refund_of_a_sale_paid_late_is_not_taken_off(self):
        number = self.sale("121.00", day="2026-06-29", paid_on="2026-07-02")
        self.refund(number, "121.00")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")
        self.assertIn("only take it off", out)

    def test_long_lines_are_printed_in_full(self):
        for _ in range(20):
            self.payments.append(
                {
                    "id": f"tr_unmatched{len(self.payments):02}",
                    "status": "paid",
                    "paidAt": "2026-10-10T10:00:00+00:00",
                    "amount": eur("1.00"),
                }
            )
        out = self.report()
        for payment in self.payments:
            self.assertIn(payment["id"], out)
        self.assertIn("paid, no Paymenter invoice.", out)

    def test_a_long_outside_name_is_cut(self):
        self.purchases(self.hetzner(10, supplier="x" * 500))
        self.assertNotIn("x" * 100, self.report())

    def test_no_nil_return_while_something_is_undecided(self):
        self.env["BTW_MONTHLY_SUPPLIERS"] = ","
        self.purchases()
        self.sale("50.00", status="pending")
        self.assertNotIn("nil return", self.report())

    def test_no_nil_return_with_a_purchase(self):
        self.env["BTW_MONTHLY_SUPPLIERS"] = ","
        self.purchases(self.hetzner(10, treatment="no_vat", vat="0.00"))
        self.assertNotIn("nil return", self.report())

    def test_a_wrong_vat_id_property_is_called_out(self):
        self.env["PAYMENTER_VAT_ID_PROPERTY"] = "nowhere"
        self.users["3"] = {"country": "Germany", "vat_id": "DE123456789"}
        self.sale("121.00", "3")
        self.assertIn("EU businesses may have been counted as consumers", self.report())

    def test_no_vat_id_warning_when_the_property_is_used(self):
        self.users["3"] = {"country": "Germany", "vat_id": "DE123456789"}
        self.sale("121.00", "3")
        self.assertNotIn("may have been counted as consumers", self.report())

    def test_credit_notes_are_left_to_a_person(self):
        self.assertIn("credit or debit notes", self.report())

    def test_another_currency_is_listed_not_counted(self):
        self.purchases(*self.quarter()[:2], self.hetzner(12, currency="USD"))
        out = self.report()
        self.assertEqual(self.row(out, "4b"), "| 4b | 200 | 42 |")
        self.assertIn("100.00 USD, not counted", out)
        self.assertNotIn("MISSING", out)

    def test_a_purchase_without_a_currency_fails(self):
        entry = self.hetzner(10)
        del entry["currency"]
        self.purchases(entry)
        self.assertIn("currency", self.run_script("btw_quarterly.py", code=1))

    def test_greece_may_be_written_el(self):
        self.purchases(*self.quarter(), self.hetzner(10, number="G-1", supplier_country="el"))
        self.assertEqual(self.row(self.report(), "4b"), "| 4b | 400 | 84 |")

    def test_an_unknown_country_code_fails(self):
        for code in ("Germany", "UK", "ZZ", ""):
            self.purchases(self.hetzner(10, supplier_country=code))
            out = self.run_script("btw_quarterly.py", code=1)
            self.assertIn("country code", out)

    def test_the_same_invoice_under_two_names_is_flagged(self):
        self.purchases(*self.quarter(), self.hetzner(10, supplier="Hetzner Online GmbH"))
        self.assertIn("same number, date and amount", self.report())

    def test_3b_is_provisional_until_confirmed(self):
        self.users["3"] = {"country": "Germany", "vat_id": "DE123456789"}
        self.sale("121.00", "3")
        self.assertEqual(self.row(self.report(), "3b"), "| 3b | 121 (provisional) |  |")

    def test_the_quarter_starts_at_midnight_in_amsterdam(self):
        for day, hour in (("2026-09-30", "21:59"), ("2026-09-30", "22:00")):
            self.sale("121.00", day=day)
            self.invoices[-1]["attributes"]["created_at"] = f"{day}T{hour}:00.000000Z"
            self.invoices[-1]["attributes"]["updated_at"] = f"{day}T{hour}:00.000000Z"
            self.payments[-1]["paidAt"] = f"{day}T{hour}:00+00:00"
        self.sale("242.00", day="2026-12-31")
        self.invoices[-1]["attributes"]["created_at"] = "2026-12-31T23:00:00.000000Z"
        self.payments[-1]["paidAt"] = "2026-12-31T23:00:00+00:00"
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn("invoice 2 of 2026-10-01", out)
        self.assertNotIn("invoice 1 of", out)
        self.assertNotIn("invoice 3 of", out)

    def test_a_mollie_payment_without_an_invoice_is_listed(self):
        self.payments.append(
            {
                "id": "tr_stray",
                "status": "paid",
                "paidAt": "2026-10-10T10:00:00+00:00",
                "amount": eur("5.00"),
            }
        )
        out = self.report()
        self.assertIn("Mollie tr_stray: paid, no Paymenter invoice.", out)
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")

    def test_refunding_a_duplicate_payment_keeps_the_sale(self):
        number = self.sale("121.00")
        self.pay_again(number, "121.00")
        self.refund(number, "121.00")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn("paid over the invoice, nothing taken off", out)
        self.assertNotIn("more than the invoice and not refunded", out)

    def test_refunding_a_duplicate_of_an_earlier_quarter_keeps_this_one(self):
        number = self.sale("121.00", day="2026-09-05")
        self.pay_again(number, "121.00", day="2026-09-05")
        self.refund(number, "121.00")
        self.sale("242.00")
        self.assertEqual(self.row(self.report(), "1a"), "| 1a | 200 | 42 |")

    def test_only_the_part_below_the_invoice_is_taken_off(self):
        number = self.sale("121.00")
        self.pay_again(number, "60.50")
        self.refund(number, "121.00")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 50 | 10 |")
        self.assertIn("60.50 of it taken off", out)

    def test_an_excess_payment_without_a_refund_is_listed(self):
        number = self.sale("121.00")
        self.pay_again(number, "121.00")
        out = self.report()
        self.assertIn("121.00 more than the invoice and not refunded", out)

    def test_a_rejected_entry_does_not_block_the_corrected_one(self):
        for rejected in (
            {"service_month": None},
            {"service_month": "2025-11"},
            {"currency": "USD"},
            {"treatment": "foreign_vat"},
        ):
            self.purchases(self.hetzner(10, **rejected), self.hetzner(10))
            out = self.report()
            self.assertEqual(self.row(out, "4b"), "| 4b | 100 | 21 |", rejected)
            self.assertNotIn("counted once", out)

    def test_the_same_number_with_other_content_fails(self):
        for other in (
            {"net": "-100.00"},
            {"date": "2026-11-02", "service_month": "2026-11"},
        ):
            self.purchases(self.hetzner(10), self.hetzner(10, **other))
            out = self.run_script("btw_quarterly.py", code=1)
            self.assertIn("Hetzner H-10", out)
            self.assertIn("100.00", out)

    def test_an_identical_entry_is_counted_once(self):
        self.purchases(self.hetzner(10), self.hetzner(10))
        out = self.report()
        self.assertEqual(self.row(out, "4b"), "| 4b | 100 | 21 |")
        self.assertIn("counted once", out)

    def test_a_private_line_needs_its_btw(self):
        line = {"what": "Screen", "net": "100.00"}
        entry = self.hetzner(10, treatment="dutch_vat", supplier_country="NL", vat="21.00")
        self.purchases({**entry, "private": [line]})
        self.assertIn("private line", self.run_script("btw_quarterly.py", code=1))

    def test_the_icp_return_is_listed_when_3b_nets_to_zero(self):
        self.users["3"] = {"country": "Germany", "vat_id": "DE123456789"}
        self.users["4"] = {"country": "Belgium", "vat_id": "BE0123456789"}
        number = self.sale("121.00", "4", day="2026-08-05")
        self.refund(number, "121.00")
        self.sale("121.00", "3")
        out = self.report()
        self.assertEqual(self.row(out, "3b"), "| 3b | 0 (provisional) |  |")
        self.assertIn("ICP return", out)
        self.assertIn("- DE123456789: 121.00", out)
        self.assertIn("- BE0123456789: -121.00", out)

    def test_a_3b_correction_is_in_the_icp_list(self):
        self.purchases(
            corrections=[
                {"quarter": "2026-Q3", "rubriek": "3b", "base": "-50.00", "vat": "0.00",
                 "vat_id": "DE123456789", "reason": "credit note"}
            ]
        )  # fmt: skip
        self.assertIn("- DE123456789 (correction of 2026-Q3): -50.00", self.report())

    def queued_refund(self, status):
        number = self.sale("121.00")
        self.refund(number, "121.00")
        self.refunds[-1]["status"] = status
        self.refunds[-1]["createdAt"] = "2026-12-30T10:00:00+00:00"

    def test_a_queued_refund_says_how_to_take_it_off_later(self):
        self.queued_refund("queued")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn("still queued, not counted", out)
        self.assertIn(
            '{"quarter": "2026-Q4", "rubriek": "1a", "base": "-100.00", "vat": "-21.00"',
            out,
        )

    def test_the_next_quarter_lists_a_refund_that_may_have_been_left_out(self):
        self.queued_refund("refunded")
        out = self.report("2027-Q1")
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")
        self.assertIn("refund re_1 of 121.00, created in 2026-Q4", out)
        self.assertIn('"base": "-100.00", "vat": "-21.00"', out)

    def test_a_refund_still_queued_a_quarter_later_is_listed(self):
        self.queued_refund("pending")
        self.assertIn("created in 2026-Q4, still pending", self.report("2027-Q1"))

    def test_repeated_mollie_items_are_counted_once(self):
        number = self.sale("242.00")
        self.refund(number, "121.00")
        self.chargebacks.append(
            {"id": "chb_1", "createdAt": "2026-12-01T10:00:00+00:00",
             "paymentId": f"tr_{number}", "amount": eur("1.00")}
        )  # fmt: skip
        self.fees.append(
            {"id": "inv_1", "reference": "M-1", "issuedAt": "2026-12-05",
             "netAmount": eur("100.00"), "vatAmount": eur("21.00")}
        )  # fmt: skip
        for items in (self.refunds, self.chargebacks, self.fees):
            items.append(items[0])
        self.purchases()
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertEqual(self.row(out, "5b"), "| 5b |  | 21 |")
        self.assertEqual(out.count("chargeback chb_1 of"), 1)

    def test_a_later_mollie_invoice_covering_the_quarter_is_listed(self):
        for number, issued, period in (
            ("M-jan", "2027-01-03", "2026-12"),
            ("M-next", "2027-01-20", "2027-01"),
        ):
            self.fees.append(
                {"id": number, "reference": number, "issuedAt": issued,
                 "netAmount": eur("100.00"), "vatAmount": eur("21.00"),
                 "lines": [{"period": period}]}
            )  # fmt: skip
        self.purchases()
        out = self.report()
        self.assertEqual(self.row(out, "5b"), "| 5b |  | 0 |")
        self.assertIn("Mollie M-jan of 2027-01-03 covers 2026-12", out)
        self.assertNotIn("M-next", out)

    def test_the_price_assumption_is_a_check(self):
        checks = self.report().split("## Checks")[1].split("## To decide")[0]
        self.assertIn("prices include 21% BTW", checks)

    def test_pages_and_repeats_are_counted_once(self):
        for _ in range(5):
            self.sale("121.00")
        self.invoices.insert(2, self.invoices[1])  # shifted onto the next page
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 500 | 105 |")
        pages = [q["page"] for _, path, q, _ in self.server.requests if path.endswith("invoices") and "page" in q]
        self.assertEqual(pages, ["1", "2", "3"])

    def test_duplicate_purchases_and_double_payments(self):
        number = self.sale("121.00")
        self.payments.append({**self.payments[0], "id": "tr_again"})
        self.purchases(*self.quarter(), self.hetzner(11))
        out = self.report()
        self.assertIn("listed twice, counted once", out)
        self.assertEqual(self.row(out, "4b"), "| 4b | 300 | 63 |")
        self.assertIn(f"invoice {number}: Mollie received 242.00", out)

    def test_missing_month_and_private_lines(self):
        storage = [{"what": "Backup space", "net": "5.00", "vat": "0.00"}]
        self.purchases(self.hetzner(10, private=storage), self.hetzner(11))
        out = self.report()
        self.assertIn("MISSING: no Hetzner invoice for 2026-12", out)
        self.assertIn("left out as private: Backup space, 5.00", out)
        self.assertEqual(self.row(out, "4b"), "| 4b | 195 | 40 |")

    def test_a_january_invoice_for_december_belongs_to_the_quarter(self):
        self.purchases(*self.quarter()[:2], self.hetzner(12, date="2027-01-02"))
        out = self.report()
        self.assertEqual(self.row(out, "4b"), "| 4b | 300 | 63 |")
        self.assertNotIn("MISSING", out)

    def test_german_vat_is_not_deducted(self):
        self.purchases(*self.quarter()[:2], self.hetzner(12, treatment="foreign_vat", vat="19.00"))
        out = self.report()
        self.assertIn("charges DE VAT (19.00)", out)
        self.assertEqual(self.row(out, "4b"), "| 4b | 200 | 42 |")
        self.assertEqual(self.row(out, "5b"), "| 5b |  | 42 |")

    def test_eu_threshold_moves_later_consumer_sales_to_oss(self):
        self.users["2"] = {"country": "Belgium"}
        self.sale("12099.00", user="2", day="2026-09-01")  # 9999.17 excl.
        self.sale("1.00", user="2", day="2026-10-01")  # 10000.00, still Dutch BTW
        crossing = self.sale("121.00", user="2", day="2026-10-02")
        self.sale("121.00")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 100 | 21 |")
        self.assertIn(f"invoice {crossing} of 2026-10-02, 121.00 incl.: EU consumer", out)
        self.assertIn("10100.00 in 2026", out)

    def test_last_years_turnover_keeps_oss_on(self):
        self.users["2"] = {"country": "Belgium"}
        self.sale("12200.00", user="2", day="2025-05-01")
        self.sale("121.00", user="2")
        self.assertEqual(self.row(self.report(), "1a"), "| 1a | 0 | 0 |")

    def test_doubtful_sales_are_listed_not_counted(self):
        self.users.update(
            {"2": {"country": "United States"}, "3": {}, "4": {"country": "Greece", "vat_id": "DE1234"}}
        )
        for user in ("2", "3", "4"):
            self.sale("121.00", user=user)
        self.sale("121.00", ref="Credit")
        self.sale("121.00", status="pending")
        out = self.report()
        self.assertEqual(self.row(out, "1a"), "| 1a | 0 | 0 |")
        for why in ("outside the EU", "no customer country", "does not fit", "top-up", "pending"):
            self.assertIn(why, out)

    def test_correction_limit(self):
        def fix(quarter, vat):
            return {"quarter": quarter, "rubriek": "5b", "base": "0", "vat": vat, "reason": "x"}

        self.purchases(corrections=[fix("2026-Q2", "1000.00"), fix("2026-Q3", "1000.01")])
        out = self.report()
        self.assertEqual(self.row(out, "5b"), "| 5b |  | 1000 |")
        self.assertIn("Correction of 2026-Q3: -1000.01 is over 1000", out)

    def test_an_api_error_gives_no_figures(self):
        self.routes["/v2/refunds"] = lambda q, b: (500, {})
        self.assertIn("HTTP 500", self.run_script("btw_quarterly.py", code=1))

    def test_a_next_page_that_is_a_local_file_is_refused(self):
        self.routes["/v2/refunds"] = lambda q, b: mollie_page("refunds", [], "file:///etc/hosts")
        self.assertIn("not a web address", self.run_script("btw_quarterly.py", code=1))

    def test_reminder_until_marked_filed(self):
        self.env["JOBS_NOW"] = "2027-01-20T09:00:00+01:00"
        self.assertIn("BTW 2026-Q4 is not marked", self.run_script("btw_remind.py"))
        memories = self.home / "memories"
        memories.mkdir()
        (memories / "MEMORY.md").write_text("BTW-FILED 2026-Q3\n")
        self.assertIn("2026-Q4", self.run_script("btw_remind.py"))
        (memories / "MEMORY.md").write_text("BTW-FILED 2026-Q4\n")
        self.assertEqual(self.run_script("btw_remind.py"), "")

    def test_only_a_whole_line_marks_a_quarter_filed(self):
        self.env["JOBS_NOW"] = "2027-01-20T09:00:00+01:00"
        memories = self.home / "memories"
        memories.mkdir()
        (memories / "MEMORY.md").write_text("Do not write BTW-FILED 2026-Q4 yet\n")
        self.assertIn("2026-Q4", self.run_script("btw_remind.py"))
        (memories / "MEMORY.md").write_text("Notes\n- BTW-FILED 2026-Q4\n")
        self.assertEqual(self.run_script("btw_remind.py"), "")

    def test_an_earlier_unfiled_quarter_keeps_its_reminder(self):
        self.env["JOBS_NOW"] = "2027-01-27T09:00:00+01:00"
        self.run_script("btw_remind.py")
        self.env["JOBS_NOW"] = "2027-07-20T09:00:00+02:00"
        out = self.run_script("btw_remind.py")
        for quarter in ("2026-Q4", "2027-Q1", "2027-Q2"):
            self.assertIn(f"BTW-FILED {quarter}", out)
        memories = self.home / "memories"
        memories.mkdir()
        (memories / "MEMORY.md").write_text("BTW-FILED 2026-Q4\nBTW-FILED 2027-Q2\n")
        out = self.run_script("btw_remind.py")
        self.assertIn("BTW-FILED 2027-Q1", out)
        self.assertNotIn("2026-Q4", out)
