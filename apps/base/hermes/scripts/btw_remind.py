"""Remind that last quarter's BTW return is not filed. Silent once the profile's
memory holds "BTW-FILED <quarter>"."""

import jobkit
from btw_quarterly import due_date, previous_quarter


def main():
    quarter = previous_quarter(jobkit.now())
    marker = f"BTW-FILED {quarter}"
    if any(marker in path.read_text() for path in (jobkit.HOME / "memories").glob("*.md")):
        return
    print(
        f"BTW {quarter} is not marked as filed. File and pay by "
        f"{due_date(quarter):%d %B %Y}. Once filed, tell Finance to remember: {marker}"
    )


if __name__ == "__main__":
    main()
