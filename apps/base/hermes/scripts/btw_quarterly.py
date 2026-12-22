"""Figures for the Dutch quarterly BTW return: rubrieken 1a, 3b, 4b and 5b.

    btw_quarterly.py [2026-Q4]

Sales come from Paymenter, refunds and Mollie's own invoices from Mollie, and
purchase invoices from a JSON file (~/btw/<quarter>.json). Nothing is filed;
every doubt is listed for a person.

The purchase file, amounts excluding BTW as strings:
{"invoices": [{"supplier": "", "number": "", "date": "YYYY-MM-DD",
   "service_month": "YYYY-MM", "supplier_country": "DE", "currency": "EUR",
   "treatment": "reverse_charge | dutch_vat | foreign_vat | no_vat",
   "net": "0.00", "vat": "0.00",
   "private": [{"what": "", "net": "0.00", "vat": "0.00"}]}],
 "corrections": [{"quarter": "2026-Q3", "rubriek": "1a | 3b | 4b | 5b",
   "base": "0.00", "vat": "0.00", "reason": "", "vat_id": "for 3b"}],
 "refunds": [{"invoice": "12", "date": "YYYY-MM-DD", "amount": "0.00"}]}
service_month is required for reverse_charge. In corrections, positive amounts
add to the rubriek. refunds are for customers who did not pay through Mollie
(PayPal, for example): Paymenter's invoice number and the amount incl. BTW.
"""

import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from pathlib import Path

import jobkit

RATE = Decimal(21)
EU_THRESHOLD = Decimal(10000)
CORRECTION_LIMIT = Decimal(1000)
CENT = Decimal("0.01")
ZERO = Decimal(0)

# Paymenter stores the country's English name.
EU = {
    "Austria": "AT", "Belgium": "BE", "Bulgaria": "BG", "Croatia": "HR",
    "Cyprus": "CY", "Czech Republic": "CZ", "Denmark": "DK", "Estonia": "EE",
    "Finland": "FI", "France": "FR", "Germany": "DE", "Greece": "GR",
    "Hungary": "HU", "Ireland": "IE", "Italy": "IT", "Latvia": "LV",
    "Lithuania": "LT", "Luxembourg": "LU", "Malta": "MT", "Netherlands": "NL",
    "Poland": "PL", "Portugal": "PT", "Romania": "RO", "Slovakia": "SK",
    "Slovenia": "SI", "Spain": "ES", "Sweden": "SE",
}  # fmt: skip

# ISO 3166-1 alpha-2.
COUNTRIES = frozenset((
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO "
    "BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ "
    "DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP "
    "GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG "
    "KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML "
    "MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE "
    "PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL "
    "SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM "
    "US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW"
).split())  # fmt: skip


def previous_quarter(today):
    year, quarter = today.year, (today.month - 1) // 3
    return f"{year}-Q{quarter}" if quarter else f"{year - 1}-Q4"


def months_of(quarter):
    match = re.fullmatch(r"(\d{4})-Q([1-4])", quarter)
    if not match:
        raise SystemExit(f"not a quarter: {quarter}")
    year, number = int(match[1]), int(match[2])
    return [f"{year}-{month:02}" for month in range(number * 3 - 2, number * 3 + 1)]


def due_date(quarter):
    """Filing and payment: the last day of the month after the quarter."""
    year, month = map(int, months_of(quarter)[-1].split("-"))
    after = date(year + month // 12, month % 12 + 1, 28) + timedelta(days=4)
    return after - timedelta(days=after.day)


def cents(amount):
    return amount.quantize(CENT, ROUND_HALF_UP)


def vat_in(gross):
    return cents(gross * RATE / (100 + RATE))


def local_date(stamp):
    return datetime.fromisoformat(stamp).astimezone(jobkit.TZ).date()


def quarter_of(day):
    return f"{day.year}-Q{(day.month - 1) // 3 + 1}"


def paymenter(path):
    """Every page of a Paymenter admin list, with its included resources."""
    base = jobkit.env("PAYMENTER_URL").rstrip("/")
    items, included, page = {}, {}, 1
    while True:
        answer = jobkit.request(
            f"{base}/api/v1/admin/{path}&per_page=100&page={page}",
            jobkit.env("PAYMENTER_TOKEN"),
        )
        items.update((item["id"], item) for item in answer["data"])
        for resource in answer.get("included", []):
            included[resource["type"], resource["id"]] = resource
        if not answer["links"].get("next") or not answer["data"]:
            return items.values(), included
        page += 1


def vat_id_property():
    return jobkit.env("PAYMENTER_VAT_ID_PROPERTY", "vat_id")


def classify(properties):
    """(kind, country code, VAT ID, why it needs a person)."""
    country = (properties.get("country") or "").strip()
    code = EU.get(country) or (country if country in EU.values() else None)
    vat_id = re.sub(r"[^A-Z0-9]", "", str(properties.get(vat_id_property()) or "").upper())
    if not country:
        return "unknown", None, vat_id, "no customer country"
    if not code:
        return "unknown", None, vat_id, "customer outside the EU"
    if code == "NL":
        return "nl", code, vat_id, None
    if not vat_id:
        return "consumer", code, vat_id, None
    prefix = "EL" if code == "GR" else code
    if not re.fullmatch(prefix + r"[A-Z0-9]{2,13}", vat_id):
        return "unknown", code, vat_id, "VAT ID does not fit the customer's country"
    return "business", code, vat_id, None


def sales():
    """Every Paymenter invoice with its amount, date and customer class, and
    whether any user has the VAT ID property."""
    users = {
        str(user["id"]): user.get("meta", {}).get("properties") or {}
        for user in paymenter("users?include=properties&sort=id")[0]
    }
    invoices, included = paymenter("invoices?include=items,user&sort=id")
    result = {}
    for invoice in invoices:
        links = invoice.get("relationships", {})
        gross, topup = ZERO, False
        lines = links.get("items", {}).get("data") or []
        for link in lines:
            item = included[link["type"], link["id"]]["attributes"]
            gross += cents(Decimal(str(item["price"])) * item["quantity"])
            topup = topup or str(item.get("reference_type")).endswith("Credit")
        user = (links.get("user", {}).get("data") or {}).get("id")
        kind, country, vat_id, doubt = classify(users.get(str(user), {}))
        if not lines:
            kind, doubt = "unknown", "invoice without items"
        elif topup:
            kind, doubt = "unknown", "account credit top-up, taxed when bought or spent?"
        elif invoice["attributes"]["currency_code"] != "EUR":
            kind, doubt = "unknown", "not in EUR"
        result[str(invoice["id"])] = {
            "id": str(invoice["id"]),
            "date": local_date(invoice["attributes"]["created_at"]),
            "updated": local_date(invoice["attributes"]["updated_at"]),
            "status": invoice["attributes"]["status"],
            "gross": gross,
            "kind": kind,
            "country": country,
            "vat_id": vat_id,
            "doubt": doubt,
        }
    return result, any(vat_id_property() in properties for properties in users.values())


def apply_eu_threshold(invoices):
    """Move consumer sales past the yearly threshold to the one-stop shop.
    Returns the net EU consumer sales per year."""
    totals = defaultdict(Decimal)
    for invoice in sorted(invoices.values(), key=lambda i: (i["date"], int(i["id"]))):
        if invoice["kind"] != "consumer" or invoice["status"] != "paid":
            continue
        year = invoice["date"].year
        totals[year] += invoice["gross"] - vat_in(invoice["gross"])
        if totals[year - 1] > EU_THRESHOLD or totals[year] > EU_THRESHOLD:
            invoice["kind"] = "oss"
    return totals


class Return:
    def __init__(self):
        self.base = defaultdict(Decimal)
        self.vat = defaultdict(Decimal)
        self.lines = defaultdict(list)
        self.icp = defaultdict(Decimal)
        self.checks = []
        self.unconfirmed = False
        self.decide = []

    def add(self, rubriek, base, vat, line):
        self.base[rubriek] += base
        self.vat[rubriek] += vat
        self.lines[rubriek].append(f"{line}: {base:.2f}, BTW {vat:.2f}")

    def add_sale(self, invoice, gross, label):
        """Count a sale, or a refund when gross is negative. False when it
        belongs to no rubriek."""
        if invoice["kind"] in ("nl", "consumer"):
            vat = vat_in(gross)
            self.add("1a", gross - vat, vat, f"{label} ({invoice['country']})")
        elif invoice["kind"] == "business":
            # Paymenter does not show the tax charged.
            self.unconfirmed = True
            self.icp[invoice["vat_id"]] += gross
            self.add("3b", gross, ZERO, f"{label} ({invoice['vat_id']})")
        else:
            return False
        return True


def add_sales(result, invoices, months):
    for invoice in sorted(invoices.values(), key=lambda i: int(i["id"])):
        if invoice["date"].strftime("%Y-%m") not in months:
            continue
        if invoice["status"] in ("cancelled", "draft"):
            continue
        label = f"invoice {invoice['id']} of {invoice['date']}"
        amount = f"{label}, {invoice['gross']:.2f} incl."
        if invoice["status"] != "paid":
            result.decide.append(
                f"{amount}: {jobkit.clean(invoice['status'])}, not counted. "
                "Under the invoice system it is taxable once issued."
            )
        elif not result.add_sale(invoice, invoice["gross"], label):
            why = invoice["doubt"] or (
                f"EU consumer in {invoice['country']} above the threshold, "
                "declare through OSS"
            )
            result.decide.append(f"{amount}: {why}. Not counted.")
        elif invoice["kind"] == "business":
            result.decide.append(
                f"{label}: counted in 3b and the ICP return. Paymenter's API does "
                "not show the tax charged: confirm it says BTW verlegd and the "
                "VAT ID is valid, else it belongs in 1a."
            )


def paid_invoice_id(payment):
    metadata = payment.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return None
    value = metadata.get("invoice_id") if isinstance(metadata, dict) else None
    return None if value is None else str(value)


def list_paid_across_quarters(result, invoices, payments, quarter):
    """Invoices count by their date. List those paid in another quarter, and
    return the earlier ones paid after their own quarter."""
    paid_on = {}
    for payment in payments.values():
        if payment["status"] == "paid":
            number, day = paid_invoice_id(payment), local_date(payment["paidAt"])
            paid_on[number] = max(day, paid_on.get(number, day))
    late = set()
    for invoice in sorted(invoices.values(), key=lambda i: int(i["id"])):
        if invoice["status"] != "paid":
            continue
        # Other gateways leave no payment date, only the last change.
        paid = paid_on.get(invoice["id"], invoice["updated"])
        dated, settled = quarter_of(invoice["date"]), quarter_of(paid)
        line = (
            f"invoice {invoice['id']}, {invoice['gross']:.2f} incl., dated "
            f"{invoice['date']}, paid {paid}"
        )
        if dated < quarter and dated < settled:
            late.add(invoice["id"])
        if dated < quarter == settled:
            result.decide.append(
                f"{line}: belongs to {dated}, not counted here. If that return "
                "left it out, enter it as a correction."
            )
        elif dated == quarter < settled:
            result.checks.append(f"{line}: counted here by its date, paid later.")
        elif settled == quarter < dated:
            result.checks.append(f"{line}: paid in advance, counted in {dated}.")
    return late


def correction(invoice, taken, quarter, refund):
    """The purchase file entry that takes a refund off in a later quarter."""
    if not invoice or invoice["status"] != "paid":
        return None
    if invoice["kind"] == "business":
        rubriek, base, vat = "3b", -taken, ZERO
    elif invoice["kind"] in ("nl", "consumer"):
        rubriek, base, vat = "1a", -(taken - vat_in(taken)), -vat_in(taken)
    else:
        return None
    entry = {
        "quarter": quarter, "rubriek": rubriek, "base": f"{base:.2f}",
        "vat": f"{vat:.2f}", "reason": f"refund {jobkit.clean(refund['id'])}",
    }  # fmt: skip
    if rubriek == "3b":
        entry["vat_id"] = invoice["vat_id"]
    return json.dumps(entry)


def mollie_by_id(path, key, **params):
    """A list that shifts while it is paged can repeat an item."""
    return {item["id"]: item for item in jobkit.mollie(path, key, **params)}


def reconcile_mollie(result, invoices, quarter):
    months = months_of(quarter)

    def in_quarter(stamp):
        return local_date(stamp).strftime("%Y-%m") in months

    # An organisation token must name the profile; an API key must not.
    profile_id = jobkit.env("MOLLIE_PROFILE_ID", "")
    profile = {"profileId": profile_id} if profile_id else {}
    payments = mollie_by_id("/v2/payments", "payments", **profile)

    late = list_paid_across_quarters(result, invoices, payments, quarter)

    refunds = sorted(
        (
            r
            for r in mollie_by_id("/v2/refunds", "refunds", **profile).values()
            if r["status"] not in ("failed", "canceled")
        ),
        key=lambda r: datetime.fromisoformat(r["createdAt"]),
    )

    def number_of(item):
        payment = payments.get(item["paymentId"])
        return paid_invoice_id(payment) if payment else None

    returned = defaultdict(Decimal)
    for refund in refunds:
        if refund["status"] == "refunded":
            returned[number_of(refund)] += Decimal(refund["amount"]["value"])

    paid, this_quarter = defaultdict(Decimal), defaultdict(list)
    for payment in payments.values():
        if payment["status"] == "paid":
            number = paid_invoice_id(payment)
            paid[number] += Decimal(payment["amount"]["value"])
            if in_quarter(payment["paidAt"]):
                this_quarter[number].append(jobkit.clean(payment["id"]))
    for number, ids in sorted(this_quarter.items(), key=lambda entry: str(entry[0])):
        invoice = invoices.get(number)
        if invoice is None:
            result.decide.append(f"Mollie {', '.join(ids)}: paid, no Paymenter invoice.")
        elif invoice["status"] != "paid":
            result.decide.append(
                f"invoice {number}: paid in Mollie, {jobkit.clean(invoice['status'])} "
                "in Paymenter."
            )
        elif paid[number] < invoice["gross"]:
            result.decide.append(
                f"invoice {number}: Mollie received {paid[number]:.2f}, the invoice "
                f"is {invoice['gross']:.2f}."
            )
        elif paid[number] - returned[number] > invoice["gross"]:
            excess = paid[number] - returned[number] - invoice["gross"]
            result.decide.append(
                f"invoice {number}: Mollie received {paid[number]:.2f}, the invoice "
                f"is {invoice['gross']:.2f}: {excess:.2f} more than the invoice and "
                "not refunded."
            )
    without = [
        i for i in invoices.values()
        if i["status"] == "paid" and i["date"].strftime("%Y-%m") in months
        and i["id"] not in paid
    ]  # fmt: skip
    if without:
        result.decide.append(
            "Counted, but not paid through Mollie (PayPal or credit): invoices "
            + ", ".join(sorted((i["id"] for i in without), key=int))
            + ". Check there that the money arrived."
        )
    else:
        result.checks.append("Every paid invoice of the quarter has a Mollie payment.")

    def original(item):
        return invoices.get(number_of(item))

    earlier = defaultdict(Decimal)
    for refund in refunds:
        amount = Decimal(refund["amount"]["value"])
        label = f"refund {jobkit.clean(refund['id'])} of {amount:.2f}"
        invoice = original(refund)
        taken = amount
        if invoice:
            # Only what leaves less than the invoice reduces the sale: the rest
            # returns a duplicate or excess payment.
            created = datetime.fromisoformat(refund["createdAt"])
            held = sum(
                Decimal(p["amount"]["value"])
                for p in payments.values()
                if p["status"] == "paid"
                and paid_invoice_id(p) == invoice["id"]
                and datetime.fromisoformat(p["paidAt"]) <= created
            ) - earlier[invoice["id"]]
            earlier[invoice["id"]] += amount
            gross = invoice["gross"]
            taken = max(gross - held + amount, ZERO) - max(gross - held, ZERO)
        made_in = quarter_of(local_date(refund["createdAt"]))
        if made_in != quarter:
            # Mollie gives no date of completion, so an earlier report may have
            # seen this refund still waiting and left it out.
            year, month = months_of(quarter)[0].split("-")
            previous = previous_quarter(date(int(year), int(month), 1))
            if made_in < quarter and refund["status"] != "refunded":
                result.decide.append(
                    f"{label}, created in {made_in}, still "
                    f"{jobkit.clean(refund['status'])}: not counted anywhere yet."
                )
            elif made_in == previous and taken:
                entry = correction(invoice, taken, made_in, refund)
                if entry:
                    result.checks.append(
                        f"{label}, created in {made_in}: if that report listed it as "
                        f"not counted, add to corrections: {entry}"
                    )
            continue
        if invoice and not taken:
            result.checks.append(
                f"{label} on invoice {invoice['id']}: returns money paid over the "
                "invoice, nothing taken off."
            )
        elif refund["status"] != "refunded":
            entry = correction(invoice, taken, quarter, refund)
            later = f" Once it is refunded, add to the next return's corrections: {entry}"
            result.decide.append(
                f"{label}: still {jobkit.clean(refund['status'])}, not counted."
                + (later if entry else "")
            )
        elif invoice and invoice["id"] in late:
            result.decide.append(
                f"{label} on invoice {invoice['id']}, paid after its own "
                "quarter: only take it off if that sale was declared."
            )
        elif invoice and invoice["status"] == "paid" and result.add_sale(invoice, -taken, label):
            part = "" if taken == amount else f", {taken:.2f} of it"
            result.decide.append(
                f"{label}{part} taken off for invoice {invoice['id']}. Confirm a "
                "credit note was issued."
            )
        else:
            result.decide.append(f"{label}: no invoice in 1a or 3b to take it off.")

    for chargeback in mollie_by_id("/v2/chargebacks", "chargebacks", **profile).values():
        if in_quarter(chargeback["createdAt"]) and not chargeback.get("reversedAt"):
            invoice = original(chargeback)
            result.decide.append(
                f"chargeback {jobkit.clean(chargeback['id'])} of "
                f"{jobkit.clean(chargeback['amount']['value'])} on "
                f"invoice {invoice['id'] if invoice else 'unknown'}: not taken off."
            )
    return bool(this_quarter), set(paid)


def add_other_refunds(result, data, invoices, in_mollie, months):
    refunded = defaultdict(Decimal)
    for entry in data.get("refunds", []):
        if missing := [f for f in ("invoice", "date", "amount") if f not in entry]:
            raise SystemExit(f"purchase file: {missing} missing in {entry}")
        number, amount = str(entry["invoice"]), amount_of(entry, "amount")
        invoice = invoices.get(number)
        if amount <= 0:
            raise SystemExit(f"purchase file: a refund is a positive amount: {entry}")
        label = f"refund of {amount:.2f} on invoice {jobkit.clean(number)}"
        refunded[number] += amount
        if str(entry["date"])[:7] not in months:
            why = "not made in this quarter"
        elif number in in_mollie:
            why = "paid through Mollie, which reports its own refunds"
        elif not invoice or invoice["status"] != "paid":
            why = "no paid invoice with that number"
        elif refunded[number] > invoice["gross"]:
            why = "more than the invoice"
        elif not result.add_sale(invoice, -amount, label):
            why = "that sale is in neither 1a nor 3b"
        else:
            result.decide.append(
                f"{label} (dated {invoice['date']}) taken off. Confirm that a credit "
                "note was issued and that the sale was declared."
            )
            continue
        result.decide.append(f"{label}: {why}, not taken off.")


def add_mollie_invoices(result, months, had_payments):
    """Whether Mollie has an invoice of its own fees in the quarter."""
    year, last = map(int, months[-1].split("-"))
    after = f"{year + last // 12}-{last % 12 + 1:02}"
    invoices = {}
    for year in sorted({months[0][:4], after[:4]}):
        invoices.update(mollie_by_id("/v2/invoices", "invoices", year=year))
    for invoice in invoices.values():
        issued = invoice["issuedAt"][:7]
        if issued == after:
            periods = {line.get("period") for line in invoice.get("lines") or []}
            if covered := sorted(periods & set(months)):
                result.checks.append(
                    f"Mollie {jobkit.clean(invoice['reference'])} of "
                    f"{invoice['issuedAt']} covers {', '.join(covered)} (BTW "
                    f"{jobkit.clean(invoice['vatAmount']['value'])}): not counted "
                    "here, it counts in the quarter of its date."
                )
        if issued not in months:
            continue
        label = f"Mollie {jobkit.clean(invoice['reference'])} of {invoice['issuedAt']}"
        if invoice["vatAmount"]["currency"] != "EUR":
            result.decide.append(f"{label}: not in EUR, not counted.")
            continue
        result.add(
            "5b",
            Decimal(invoice["netAmount"]["value"]),
            Decimal(invoice["vatAmount"]["value"]),
            label,
        )
    found = any(i["issuedAt"][:7] in months for i in invoices.values())
    if had_payments and not found:
        result.decide.append(
            "Mollie took payments but its API has no invoice for its own fees. Any "
            "BTW on those fees is only in 5b if the purchase file has the invoice."
        )
    return found


def amount_of(entry, field):
    try:
        return cents(Decimal(str(entry.get(field, "0"))))
    except ArithmeticError:
        raise SystemExit(f"purchase file: {field} is not an amount: {entry}") from None


def add_purchases(result, data, months, mollie_invoiced):
    counted, alike = {}, {}
    monthly = [s for s in jobkit.env("BTW_MONTHLY_SUPPLIERS", "Hetzner").split(",") if s]
    found = {(supplier, month): False for supplier in monthly for month in months}
    for entry in data.get("invoices", []):
        missing = [
            f for f in (
                "supplier", "number", "date", "supplier_country", "treatment",
                "currency", "net", "vat",
            )
            if f not in entry
        ]  # fmt: skip
        if missing:
            raise SystemExit(f"purchase file: {missing} missing in {entry}")
        supplier, number = str(entry["supplier"]), str(entry["number"])
        country = str(entry["supplier_country"]).upper()
        country = "GR" if country == "EL" else country
        if country not in COUNTRIES:
            raise SystemExit(f"purchase file: not a two-letter country code in {entry}")
        treatment = entry["treatment"]
        label = f"{jobkit.clean(supplier)} {jobkit.clean(number)} of {jobkit.clean(entry['date'])}"
        key = (supplier.casefold(), re.sub(r"\s", "", number).casefold())
        if mollie_invoiced and "mollie" in supplier.casefold():
            result.checks.append(f"{label}: left out, Mollie's invoices come from its API.")
            continue

        # Services from abroad belong to the quarter they were delivered in,
        # Dutch BTW to the quarter it was charged in.
        if treatment == "reverse_charge":
            month = entry.get("service_month")
            if not month:
                result.decide.append(f"{label}: no service month, not counted.")
                continue
        else:
            month = str(entry["date"])[:7]
        for name in monthly:
            service = entry.get("service_month") or month
            if name.casefold() in supplier.casefold() and (name, service) in found:
                found[name, service] = True
        if month not in months:
            result.decide.append(
                f"{label}: belongs to {jobkit.clean(month)}, not counted. If it was never "
                "declared, enter it as a correction."
            )
            continue

        net, vat = amount_of(entry, "net"), amount_of(entry, "vat")
        currency = str(entry["currency"]).upper()
        if currency != "EUR":
            result.decide.append(
                f"{label}: {net:.2f} {jobkit.clean(currency)}, not counted. Enter it "
                "in EUR at the rate you use."
            )
            continue
        # Only an entry that is counted can make a later one a duplicate.
        content = (
            str(entry["date"]), net, vat, treatment, country,
            entry.get("service_month"), entry.get("private"),
        )  # fmt: skip
        if key in counted:
            first, first_net = counted[key]
            if content != first:
                raise SystemExit(
                    f"purchase file: {label} is there twice with different content, "
                    f"net {first_net:.2f} and {amount_of(entry, 'net'):.2f}. Remove the wrong entry, or if "
                    "both are real (a credit note, a reused number), add its date or "
                    '"credit" to the number.'
                )
            result.checks.append(f"{label} is listed twice, counted once.")
            continue
        same = (key[1], str(entry["date"]), net)
        if alike.setdefault(same, supplier) != supplier:
            result.decide.append(
                f"{label}: same number, date and amount as an invoice from "
                f"{jobkit.clean(alike[same])}. Both counted: check for a duplicate."
            )
        for private in entry.get("private", []):
            if "net" not in private or "vat" not in private:
                raise SystemExit(f"purchase file: a private line needs net and vat: {entry}")
            net -= amount_of(private, "net")
            vat -= amount_of(private, "vat")
            result.checks.append(
                f"{label}: left out as private: {jobkit.clean(private.get('what'))}, "
                f"{amount_of(private, 'net'):.2f}."
            )

        if treatment == "dutch_vat" and country == "NL":
            counted[key] = content, amount_of(entry, "net")
            result.add("5b", net, vat, label)
        elif treatment == "reverse_charge" and country != "NL" and country in EU.values():
            if amount_of(entry, "vat"):
                result.decide.append(f"{label}: says reverse charge but charges BTW. Not counted.")
                continue
            counted[key] = content, amount_of(entry, "net")
            due = cents(net * RATE / 100)
            result.add("4b", net, due, label)
            result.add("5b", net, due, label)
        elif treatment == "reverse_charge":
            rubriek = "2a" if country == "NL" else "4a"
            result.decide.append(
                f"{label}: reverse charge from {jobkit.clean(country)} belongs in rubriek {rubriek}, "
                f"net {net:.2f}. Not calculated."
            )
        elif treatment == "foreign_vat":
            result.decide.append(
                f"{label}: charges {jobkit.clean(country)} VAT ({vat:.2f}), which is not deductible "
                "here. Not in 4b or 5b: ask for a reverse-charge invoice."
            )
        elif treatment == "no_vat":
            counted[key] = content, amount_of(entry, "net")
            result.checks.append(f"{label}: no VAT, nothing to declare.")
        else:
            result.decide.append(
                f"{label}: {jobkit.clean(treatment)} from {jobkit.clean(country)} is not "
                "understood, not counted."
            )

    for (supplier, month), present in found.items():
        if not present:
            result.decide.append(f"MISSING: no {supplier} invoice for {month}.")


def add_corrections(result, data, quarter):
    by_quarter = defaultdict(list)
    for entry in data.get("corrections", []):
        if entry.get("rubriek") not in ("1a", "3b", "4b", "5b"):
            raise SystemExit(f"purchase file: unknown rubriek in {entry}")
        months_of(entry.get("quarter", ""))
        if entry["quarter"] >= quarter:
            raise SystemExit(f"purchase file: a correction is for an earlier quarter: {entry}")
        by_quarter[entry["quarter"]].append(entry)
    for earlier, entries in sorted(by_quarter.items()):
        balance = sum(
            (-1 if e["rubriek"] == "5b" else 1) * amount_of(e, "vat") for e in entries
        )
        if abs(balance) > CORRECTION_LIMIT:
            result.decide.append(
                f"Correction of {earlier}: {balance:.2f} is over {CORRECTION_LIMIT}. "
                "File a suppletie; not included here."
            )
            continue
        for entry in entries:
            if entry["rubriek"] == "3b":
                vat_id = jobkit.clean(entry.get("vat_id") or "VAT ID not given")
                result.icp[f"{vat_id} (correction of {earlier})"] += amount_of(entry, "base")
            result.add(
                entry["rubriek"],
                amount_of(entry, "base"),
                amount_of(entry, "vat"),
                f"correction of {earlier}: {jobkit.clean(entry.get('reason', ''), 200)}",
            )


def euros(amount, rounding):
    return int(amount.to_integral_value(rounding))


def report(result, quarter, totals, purchases, path):
    # Whole euros in your favour: down for what you owe, up for what you deduct.
    vat = {
        "1a": euros(result.vat["1a"], ROUND_FLOOR),
        "3b": "",
        "4b": euros(result.vat["4b"], ROUND_FLOOR),
        "5b": euros(result.vat["5b"], ROUND_CEILING),
    }
    year = int(quarter[:4])
    assumed = (
        "Assumed: BTW is due on the invoice date of paid invoices. Check whether "
        "you may use the cash system."
    )
    notes = (
        "Paymenter's API does not expose credit or debit notes. Check whether any "
        "were issued this quarter and enter them as corrections or by hand."
    )
    outside = (
        "Refunds and chargebacks outside Mollie, such as PayPal's, are not visible "
        "here. Look them up there and enter this quarter's under refunds."
    )

    print(f"# BTW return {quarter}\n")
    print(f"File and pay by {due_date(quarter):%d %B %Y}. Money must have arrived by then.\n")
    if purchases is None:
        print(
            f"PURCHASES NOT ENTERED: 4b and 5b are unknown. Write {path} (format "
            "at the top of this script) and run it again.\n"
        )
    print("| Rubriek | Amount excl. BTW | BTW |\n|---|---|---|")
    for rubriek in ("1a", "3b", "4b", "5b"):
        if purchases is None and rubriek in ("4b", "5b"):
            print(f"| {rubriek} | pending | pending |")
            continue
        base = "" if rubriek == "5b" else euros(result.base[rubriek], ROUND_FLOOR)
        if rubriek == "3b" and result.unconfirmed:
            base = f"{base} (provisional)"
        print(f"| {rubriek} | {base} | {vat[rubriek]} |")
    if purchases is not None:
        due = vat["1a"] + vat["4b"]
        print(f"| 5a owed | | {due} |")
        print(f"| To pay (5a - 5b) | | {due - vat['5b']} |")
        entered = any(purchases.get(k) for k in ("invoices", "corrections", "refunds"))
        if not (entered or result.decide or any(result.lines.values())):
            print("\nNothing to report: file a nil return, it is still mandatory.")

    if result.unconfirmed:
        print(
            "\n3b is provisional until each business sale below is confirmed as "
            "reverse charged. If BTW was charged, 1a and the amount to pay go up."
        )
    print(
        f"\nEU consumer sales excl. BTW: {totals[year]:.2f} in {year}, "
        f"{totals[year - 1]:.2f} in {year - 1}, threshold {EU_THRESHOLD}."
    )
    if result.icp:
        print("\n3b also needs an ICP return for the same quarter, per customer:")
        for vat_id, amount in sorted(result.icp.items()):
            print(f"- {vat_id}: {amount:.2f}")
    for title, lines in (
        ("Checks", result.checks),
        ("To decide", [*result.decide, outside, notes, assumed]),
        *((f"Behind {r}", result.lines[r]) for r in ("1a", "3b", "4b", "5b")),
    ):
        if lines:
            print(f"\n## {title}")
            print("\n".join(f"- {line}" for line in lines))


def main():
    quarter = sys.argv[1] if len(sys.argv) > 1 else previous_quarter(jobkit.now())
    months = months_of(quarter)
    path = Path.home() / "btw" / f"{quarter}.json"
    purchases = json.loads(path.read_text(), parse_float=Decimal) if path.exists() else None

    result = Return()
    result.checks.append(
        f"Assumption, not verified: Paymenter prices include {RATE}% BTW for NL and "
        "EU consumers. Check Paymenter's tax settings."
    )
    invoices, has_vat_ids = sales()
    if not has_vat_ids:
        result.checks.insert(
            0,
            f"WARNING: no Paymenter user has the property {vat_id_property()!r}. EU "
            "businesses may have been counted as consumers. Check "
            "PAYMENTER_VAT_ID_PROPERTY.",
        )
    totals = apply_eu_threshold(invoices)
    add_sales(result, invoices, months)
    had_payments, in_mollie = reconcile_mollie(result, invoices, quarter)
    mollie_invoiced = add_mollie_invoices(result, months, had_payments)
    if purchases is not None:
        add_other_refunds(result, purchases, invoices, in_mollie, months)
        add_purchases(result, purchases, months, mollie_invoiced)
        add_corrections(result, purchases, quarter)
    report(result, quarter, totals, purchases, path)


if __name__ == "__main__":
    main()
