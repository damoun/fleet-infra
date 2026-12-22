"""Remind of every BTW quarter that is not filed. A quarter is filed once the
profile's memory has the line "BTW-FILED <quarter>"."""

import jobkit
from btw_quarterly import due_date, months_of, previous_quarter


def next_quarter(quarter):
    year, month = map(int, months_of(quarter)[-1].split("-"))
    return f"{year + month // 12}-Q{month % 12 // 3 + 1}"


def main():
    latest = previous_quarter(jobkit.now())
    state = jobkit.load_state("btw_remind") or {"pending": [], "seen": None}
    pending = set(state["pending"])
    # Every quarter since the last run, so that a missed run loses none.
    quarter = next_quarter(state["seen"]) if state["seen"] else latest
    while quarter <= latest:
        pending.add(quarter)
        quarter = next_quarter(quarter)

    filed = {
        line.strip(" \t-*.`")
        for path in (jobkit.HOME / "memories").glob("*.md")
        for line in path.read_text().splitlines()
    }
    pending = sorted(q for q in pending if f"BTW-FILED {q}" not in filed)
    for quarter in pending:
        print(
            f"BTW {quarter} is not marked as filed. File and pay by "
            f"{due_date(quarter):%d %B %Y}. Once filed, tell Finance to remember: "
            f"BTW-FILED {quarter}"
        )
    jobkit.save_state("btw_remind", {"pending": pending, "seen": latest})


if __name__ == "__main__":
    main()
