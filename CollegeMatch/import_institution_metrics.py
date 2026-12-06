"""Import nullable school-level fields from the College Scorecard CSV."""

import argparse
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import subprocess
import tempfile

DEFAULT_SCORECARD = (
    Path.home() / "Downloads" / "College_Scorecard_Raw_Data_06032026"
    / "Most-Recent-Cohorts-Institution.csv"
)
MYSQL = Path("/opt/homebrew/opt/mysql@8.4/bin/mysql")
SCORECARD_FIELDS = (
    "UNITID", "STABBR", "TUITIONFEE_IN", "TUITIONFEE_OUT",
    "MD_EARN_WNE_P10", "UGDS", "ADM_RATE",
)
INSERT_METRICS = """
INSERT INTO UNIVERSITY_METRICS
    (UNITID, state_code, in_state_tuition, out_of_state_tuition,
     earnings_10yr, undergraduates, admission_rate)
SELECT src.UNITID, src.state_code, src.in_state_tuition, src.out_of_state_tuition,
       src.earnings_10yr, src.undergraduates, src.admission_rate
FROM SCORECARD_IMPORT AS src
JOIN UNIVERSITY AS u ON u.UNITID = src.UNITID
ON DUPLICATE KEY UPDATE
    state_code = src.state_code,
    in_state_tuition = src.in_state_tuition,
    out_of_state_tuition = src.out_of_state_tuition,
    earnings_10yr = src.earnings_10yr,
    undergraduates = src.undergraduates,
    admission_rate = src.admission_rate;
SELECT COUNT(*) AS institutions_with_metrics FROM UNIVERSITY_METRICS
WHERE state_code IS NOT NULL OR in_state_tuition IS NOT NULL
   OR out_of_state_tuition IS NOT NULL OR earnings_10yr IS NOT NULL
   OR undergraduates IS NOT NULL OR admission_rate IS NOT NULL;
"""


def number(raw, maximum, whole=True):
    try:
        value = Decimal(raw.strip())
    except (AttributeError, InvalidOperation):
        return None
    if not value.is_finite() or not 0 <= value <= maximum:
        return None
    if whole:
        return int(value) if value == value.to_integral_value() else None
    return format(value.quantize(Decimal("0.000001")), "f")


def collect_metrics(path):
    records = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        missing = set(SCORECARD_FIELDS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Scorecard CSV is missing columns: {', '.join(sorted(missing))}")
        for row in reader:
            unitid = number(row["UNITID"], 2147483647)
            if not unitid:
                continue
            state = (row["STABBR"] or "").strip().upper()
            values = (
                f"'{state}'" if re.fullmatch("[A-Z]{2}", state) else None,
                *(number(row[key], 4294967295) for key in SCORECARD_FIELDS[2:6]),
                number(row["ADM_RATE"], 1, whole=False),
            )
            records[unitid] = values
    if not records:
        raise ValueError("No institution IDs were found in the Scorecard CSV.")
    return records


def import_metrics(scorecard, mysql, schema, extra_sql=""):
    records = collect_metrics(scorecard) if scorecard is not None else {}
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as sql:
        sql.write(extra_sql + "\n" + schema)
        if records:
            sql.write("\nCREATE TEMPORARY TABLE SCORECARD_IMPORT LIKE UNIVERSITY_METRICS;\n")
            rows = list(records.items())
            for start in range(0, len(rows), 500):
                sql.write("INSERT INTO SCORECARD_IMPORT VALUES\n")
                values = [
                    "(" + ", ".join("NULL" if item is None else str(item) for item in (unitid, *fields)) + ")"
                    for unitid, fields in rows[start:start + 500]
                ]
                sql.write(",\n".join(values) + ";\n")
            sql.write(INSERT_METRICS)
        sql.seek(0)
        subprocess.run(
            [str(mysql), "--no-defaults", "--protocol=TCP", "-h", "127.0.0.1",
             "-P", "3306", "-u", "root", "--skip-password",
             "--default-character-set=utf8mb4", "-D", "college_explorer"],
            stdin=sql, check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scorecard", type=Path, nargs="?", default=DEFAULT_SCORECARD)
    parser.add_argument("--mysql", type=Path, default=MYSQL)
    args = parser.parse_args()
    schema = Path(__file__).with_name("institution_metrics.sql").read_text(encoding="utf-8")
    try:
        import_metrics(args.scorecard.expanduser(), args.mysql.expanduser(), schema)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Scorecard import failed: {error}\n")


if __name__ == "__main__":
    main()
