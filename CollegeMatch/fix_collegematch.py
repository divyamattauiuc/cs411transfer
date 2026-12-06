"""Integrate the CollegeMatch UI with the existing local MySQL database."""

import argparse
import ast
from pathlib import Path
import subprocess
import tempfile


FILES = {
    'favorites_features.py': r'''"""Persisted favorites, comparisons, and major insights for CollegeMatch."""

import pymysql
from flask import Blueprint, current_app, jsonify, request


FAVORITES_SQL = """
    SELECT u.UNITID AS id, u.INSTNM AS name, f.note, f.priority
    FROM FAVORITE AS f
    JOIN UNIVERSITY AS u ON u.UNITID = f.UNITID
    ORDER BY f.priority DESC, u.INSTNM, u.UNITID
"""

COMPARE_SCHOOLS_SQL = """
    SELECT u.UNITID AS id, u.INSTNM AS name,
           COUNT(DISTINCT o.CIPCODE) AS program_count,
           COUNT(DISTINCT d.CREDLEV) AS degree_level_count
    FROM FAVORITE AS f
    JOIN UNIVERSITY AS u ON u.UNITID = f.UNITID
    LEFT JOIN OFFERS AS o ON o.UNITID = u.UNITID
    LEFT JOIN DEGREE AS d ON d.CREDLEV = o.CREDLEV
    GROUP BY u.UNITID, u.INSTNM
    ORDER BY u.INSTNM, u.UNITID
"""

SHARED_PROGRAMS_SQL = """
    SELECT p.CIPCODE AS program_code, p.CIPDESC AS program_name,
           COUNT(DISTINCT f.UNITID) AS school_count
    FROM FAVORITE AS f
    JOIN OFFERS AS o ON o.UNITID = f.UNITID
    JOIN PROGRAM AS p ON p.CIPCODE = o.CIPCODE
    GROUP BY p.CIPCODE, p.CIPDESC
    HAVING COUNT(DISTINCT f.UNITID) >= 2
    ORDER BY school_count DESC, program_name, program_code
"""


def favorite_fields(body):
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object.")

    note = body.get("note", "")
    priority = body.get("priority", 3)
    if not isinstance(note, str) or len(note) > 500:
        raise ValueError("The note must be text with at most 500 characters.")
    if type(priority) is not int or not 1 <= priority <= 5:
        raise ValueError("Priority must be a whole number from 1 to 5.")

    return note, priority


def register_favorites_features(app, db_connection):
    api = Blueprint("collegematch_features", __name__)

    @api.errorhandler(pymysql.MySQLError)
    def database_error(error):
        current_app.logger.error(
            "CollegeMatch favorites database operation failed", exc_info=error
        )
        return jsonify(error="Database operation failed. Check the Flask log."), 503

    @api.get("/api/favorites")
    def list_favorites():
        with db_connection() as connection, connection.cursor() as cursor:
            cursor.execute(FAVORITES_SQL)
            return jsonify(cursor.fetchall())

    @api.post("/api/favorites")
    def create_favorite():
        body = request.get_json(silent=True)
        try:
            note, priority = favorite_fields(body)
            unitid = body.get("unitid")
            if type(unitid) is not int or not 1 <= unitid <= 2147483647:
                raise ValueError("Select a valid university.")
        except ValueError as error:
            return jsonify(error=str(error)), 400

        with db_connection() as connection, connection.cursor() as cursor:
            try:
                cursor.execute(
                    "INSERT INTO FAVORITE (UNITID, note, priority) VALUES (%s, %s, %s)",
                    (unitid, note, priority),
                )
                connection.commit()
            except pymysql.err.IntegrityError as error:
                connection.rollback()
                code = error.args[0]
                if code == 1062:
                    return jsonify(error="This university is already saved."), 409
                if code == 1452:
                    return jsonify(error="University not found."), 404
                raise

        return jsonify(id=unitid, note=note, priority=priority), 201

    @api.patch("/api/favorites/<int:unitid>")
    def update_favorite(unitid):
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not {"note", "priority"} <= body.keys():
            return jsonify(error="Provide both note and priority."), 400
        try:
            note, priority = favorite_fields(body)
        except ValueError as error:
            return jsonify(error=str(error)), 400

        with db_connection() as connection, connection.cursor() as cursor:
            # Lock the row while checking existence so a no-op edit works too.
            cursor.execute(
                "SELECT UNITID FROM FAVORITE WHERE UNITID = %s FOR UPDATE",
                (unitid,),
            )
            if cursor.fetchone() is None:
                connection.rollback()
                return jsonify(error="Favorite not found."), 404

            cursor.execute(
                "UPDATE FAVORITE SET note = %s, priority = %s WHERE UNITID = %s",
                (note, priority, unitid),
            )
            connection.commit()

        return jsonify(id=unitid, note=note, priority=priority)

    @api.delete("/api/favorites/<int:unitid>")
    def delete_favorite(unitid):
        with db_connection() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM FAVORITE WHERE UNITID = %s", (unitid,))
            if cursor.rowcount == 0:
                connection.rollback()
                return jsonify(error="Favorite not found."), 404
            connection.commit()

        return "", 204

    @api.get("/api/favorites/<int:unitid>/history")
    def favorite_history(unitid):
        with db_connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT old_priority, new_priority, changed_at
                FROM FAVORITE_PRIORITY_HISTORY
                WHERE UNITID = %s
                ORDER BY change_id DESC
                """,
                (unitid,),
            )
            return jsonify(cursor.fetchall())

    @api.get("/api/compare/favorites")
    def compare_favorites():
        with db_connection() as connection, connection.cursor() as cursor:
            try:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute(
                    "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY"
                )
                cursor.execute(COMPARE_SCHOOLS_SQL)
                schools = cursor.fetchall()
                cursor.execute(SHARED_PROGRAMS_SQL)
                shared_programs = cursor.fetchall()
                connection.commit()
            except pymysql.MySQLError:
                connection.rollback()
                raise

        return jsonify(schools=schools, shared_programs=shared_programs)

    @api.get("/api/favorites/major-insights")
    def major_insights():
        keyword = request.args.get("keyword", "").strip()
        if not 1 <= len(keyword) <= 255:
            return jsonify(error="Enter a major keyword of 1 to 255 characters."), 400

        with db_connection() as connection, connection.cursor() as cursor:
            try:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute(
                    "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY"
                )
                cursor.execute("CALL FavoriteMajorInsights(%s)", (keyword,))
                summary = cursor.fetchone()
                cursor.nextset()
                programs = cursor.fetchall()
                while cursor.nextset():
                    pass
                connection.commit()
            except pymysql.MySQLError:
                connection.rollback()
                raise

        return jsonify(
            matching_school_count=summary["matching_school_count"],
            programs=programs,
        )

    app.register_blueprint(api)
''',
    'favorites_features.sql': r'''-- Apply to the existing college_explorer database using the MySQL CLI.
CREATE TABLE IF NOT EXISTS FAVORITE (
    UNITID INT PRIMARY KEY,
    note VARCHAR(500) NOT NULL DEFAULT '',
    priority TINYINT NOT NULL DEFAULT 3,
    CONSTRAINT fk_favorite_university
        FOREIGN KEY (UNITID) REFERENCES UNIVERSITY(UNITID),
    CONSTRAINT chk_favorite_priority CHECK (priority BETWEEN 1 AND 5)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS FAVORITE_PRIORITY_HISTORY (
    change_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    UNITID INT NOT NULL,
    old_priority TINYINT NOT NULL,
    new_priority TINYINT NOT NULL,
    changed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_history_favorite FOREIGN KEY (UNITID)
        REFERENCES FAVORITE(UNITID) ON DELETE CASCADE
) ENGINE=InnoDB;

DELIMITER $$

CREATE TRIGGER IF NOT EXISTS favorite_priority_changed
AFTER UPDATE ON FAVORITE
FOR EACH ROW
BEGIN
    IF OLD.priority <> NEW.priority THEN
        INSERT INTO FAVORITE_PRIORITY_HISTORY
            (UNITID, old_priority, new_priority)
        VALUES (NEW.UNITID, OLD.priority, NEW.priority);
    END IF;
END$$

CREATE PROCEDURE IF NOT EXISTS FavoriteMajorInsights(IN p_keyword VARCHAR(255))
READS SQL DATA
BEGIN
    DECLARE v_keyword VARCHAR(255);
    DECLARE v_pattern VARCHAR(512);

    SET v_keyword = TRIM(p_keyword);
    IF v_keyword IS NULL OR v_keyword = '' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Enter a major keyword';
    END IF;

    -- Treat wildcard characters typed by the user as literal characters.
    SET v_pattern = CONCAT('%', REPLACE(REPLACE(REPLACE(
        v_keyword, '!', '!!'), '%', '!%'), '_', '!_'), '%');

    -- Advanced query 1: count distinct matching schools using joins and grouping.
    SELECT COUNT(*) AS matching_school_count
    FROM (
        SELECT f.UNITID
        FROM FAVORITE AS f
        JOIN OFFERS AS o ON o.UNITID = f.UNITID
        JOIN PROGRAM AS p ON p.CIPCODE = o.CIPCODE
        WHERE p.CIPDESC LIKE v_pattern ESCAPE '!'
        GROUP BY f.UNITID
    ) AS matching_schools;

    -- Advanced query 2: aggregate school coverage for each matching program.
    SELECT p.CIPCODE AS program_code, p.CIPDESC AS program_name,
           COUNT(DISTINCT f.UNITID) AS school_count
    FROM FAVORITE AS f
    JOIN OFFERS AS o ON o.UNITID = f.UNITID
    JOIN PROGRAM AS p ON p.CIPCODE = o.CIPCODE
    WHERE p.CIPDESC LIKE v_pattern ESCAPE '!'
    GROUP BY p.CIPCODE, p.CIPDESC
    ORDER BY school_count DESC, program_name, program_code;
END$$

DELIMITER ;
''',
    'institution_features.py': r'''"""University filters and side-by-side comparison backed by Scorecard data."""

import pymysql
from flask import Blueprint, current_app, jsonify, request

LATEST_RANK = """
    LEFT JOIN RANKING AS r ON r.UNITID = u.UNITID
         AND r.YEAR = (SELECT MAX(rr.YEAR) FROM RANKING AS rr WHERE rr.UNITID = u.UNITID)
"""

FIELDS = """
    u.UNITID AS id, u.INSTNM AS name, r.RANK AS latest_rank, r.YEAR AS rank_year,
    m.state_code, m.in_state_tuition, m.out_of_state_tuition,
    m.earnings_10yr, m.undergraduates, m.admission_rate
"""

SIZES = {
    "small": "m.undergraduates < 5000",
    "medium": "m.undergraduates >= 5000 AND m.undergraduates < 15000",
    "large": "m.undergraduates >= 15000",
}


def register_institution_features(app, db_connection):
    api = Blueprint("institution_features", __name__)

    @api.errorhandler(pymysql.MySQLError)
    def database_error(error):
        current_app.logger.error("CollegeMatch query failed", exc_info=error)
        return jsonify(error="Database query failed. See the Flask Terminal."), 503

    @api.get("/api/university-filters")
    def filters():
        with db_connection() as connection, connection.cursor() as cursor:
            cursor.execute("""
                SELECT DISTINCT state_code
                FROM UNIVERSITY_METRICS WHERE state_code IS NOT NULL ORDER BY state_code
            """)
            states = [row["state_code"] for row in cursor.fetchall()]
            cursor.execute("SELECT EXISTS (SELECT 1 FROM UNIVERSITY_METRICS) AS available")
            available = bool(cursor.fetchone()["available"])
        return jsonify(states=states, metrics_available=available)

    @api.get("/api/explore")
    def explore_results():
        args = request.args
        name, major = args.get("name", "").strip(), args.get("major", "").strip()
        clauses = ["u.INSTNM LIKE %s"]
        values = [f"%{name}%"]
        tuition = "m.out_of_state_tuition" if args.get("tuition_type") == "out-of-state" else "m.in_state_tuition"
        if major:
            clauses.append("""
                EXISTS (SELECT 1 FROM OFFERS AS o
                        JOIN PROGRAM AS p ON p.CIPCODE = o.CIPCODE
                        WHERE o.UNITID = u.UNITID AND p.CIPDESC LIKE %s)
            """)
            values.append(f"%{major}%")

        state = args.get("location", "").strip().upper()
        if state:
            clauses.append("m.state_code = %s")
            values.append(state)

        size = args.get("size")
        if size in SIZES:
            clauses.append(SIZES[size])

        try:
            for key, comparison, minimum, maximum in (
                ("max_tuition", f"{tuition} <= %s", 0, 1000000),
                ("min_earnings", "m.earnings_10yr >= %s", 0, 10000000),
                ("max_acceptance", "m.admission_rate <= %s / 100.0", 0, 100),
            ):
                raw = args.get(key, "")
                if raw:
                    number = int(raw)
                    if not minimum <= number <= maximum:
                        raise ValueError
                    clauses.append(comparison)
                    values.append(number)
        except ValueError:
            return jsonify(error="One of the numeric filters is invalid."), 400

        ordering = {
            "name": "u.INSTNM, u.UNITID",
            "tuition-asc": f"{tuition} IS NULL, {tuition}, u.INSTNM, u.UNITID",
        }.get(args.get("sort"), "r.RANK IS NULL, r.RANK, u.INSTNM, u.UNITID")
        sql = f"""
            SELECT {FIELDS}
            FROM UNIVERSITY AS u
            LEFT JOIN UNIVERSITY_METRICS AS m ON m.UNITID = u.UNITID
            {LATEST_RANK}
            WHERE {' AND '.join(clauses)}
            ORDER BY {ordering}
            LIMIT 200
        """
        with db_connection() as connection, connection.cursor() as cursor:
            cursor.execute(sql, values)
            return jsonify(cursor.fetchall())

    @api.get("/api/compare/schools")
    def compare_selected():
        raw = request.args.get("ids", "")
        try:
            ids = list(dict.fromkeys(int(part) for part in raw.split(","))) if raw else []
            if len(ids) > 3 or any(value < 1 or value > 2147483647 for value in ids):
                raise ValueError
        except ValueError:
            return jsonify(error="Select up to three valid university IDs."), 400
        if not ids:
            return jsonify(schools=[], shared_programs=[])

        placeholders = ", ".join(["%s"] * len(ids))
        schools_sql = f"""
            SELECT {FIELDS}, counts.program_count, counts.degree_level_count
            FROM UNIVERSITY AS u
            LEFT JOIN UNIVERSITY_METRICS AS m ON m.UNITID = u.UNITID
            {LATEST_RANK}
            JOIN (
                SELECT selected.UNITID,
                       COUNT(DISTINCT o.CIPCODE) AS program_count,
                       COUNT(DISTINCT d.CREDLEV) AS degree_level_count
                FROM UNIVERSITY AS selected
                LEFT JOIN OFFERS AS o ON o.UNITID = selected.UNITID
                LEFT JOIN DEGREE AS d ON d.CREDLEV = o.CREDLEV
                WHERE selected.UNITID IN ({placeholders})
                GROUP BY selected.UNITID
            ) AS counts ON counts.UNITID = u.UNITID
        """
        shared_sql = f"""
            SELECT p.CIPCODE AS program_code, p.CIPDESC AS program_name,
                   COUNT(DISTINCT o.UNITID) AS school_count
            FROM UNIVERSITY AS u
            JOIN OFFERS AS o ON o.UNITID = u.UNITID
            JOIN PROGRAM AS p ON p.CIPCODE = o.CIPCODE
            WHERE u.UNITID IN ({placeholders})
            GROUP BY p.CIPCODE, p.CIPDESC
            HAVING COUNT(DISTINCT o.UNITID) >= 2
            ORDER BY school_count DESC, program_name, program_code
        """
        with db_connection() as connection, connection.cursor() as cursor:
            try:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                cursor.execute(schools_sql, ids)
                schools = {school["id"]: school for school in cursor.fetchall()}
                cursor.execute(shared_sql, ids)
                shared = cursor.fetchall()
                connection.commit()
            except pymysql.MySQLError:
                connection.rollback()
                raise
        return jsonify(
            schools=[schools[unitid] for unitid in ids if unitid in schools],
            shared_programs=shared,
        )

    app.register_blueprint(api)
''',
    'institution_metrics.sql': r'''CREATE TABLE IF NOT EXISTS UNIVERSITY_METRICS (
    UNITID INT PRIMARY KEY,
    state_code CHAR(2),
    in_state_tuition INT UNSIGNED,
    out_of_state_tuition INT UNSIGNED,
    earnings_10yr INT UNSIGNED,
    undergraduates INT UNSIGNED,
    admission_rate DECIMAL(7,6),
    CONSTRAINT fk_metrics_university FOREIGN KEY (UNITID) REFERENCES UNIVERSITY(UNITID),
    CONSTRAINT chk_metrics_admissions CHECK (admission_rate BETWEEN 0 AND 1)
) ENGINE=InnoDB;
''',
    'import_institution_metrics.py': r'''"""Import nullable school-level fields from the College Scorecard CSV."""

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
''',
    'static/script.js': r'''"use strict";

const COMPARE_KEY = "collegeMatchCompareIds";
const LEGACY_FAVORITES = "collegeMatchFavoritesIds";
const MIGRATED_KEY = "collegeMatchFavoritesImported";
const byId = (id) => document.getElementById(id);
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", maximumFractionDigits: 0,
});
const money = (value) => value == null ? "—" : dollars.format(value);
const percent = (value) => value == null ? "—" : `${(Number(value) * 100).toFixed(1)}%`;
const rank = (school) => school.latest_rank == null ? "—" : `#${school.latest_rank} (${school.rank_year})`;

function node(tag, text) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  return item;
}

function status(text) {
  byId("page-status").textContent = text;
}

async function api(path, { params = {}, method = "GET", body } = {}) {
  const url = new URL(path, window.location.origin);
  for (const [key, value] of Object.entries(params)) {
    if (value !== "" && value != null) url.searchParams.set(key, value);
  }
  const options = { method };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  if (response.status === 204) return;
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) {
    const error = new Error(result?.error || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return result;
}

function storedIds(key) {
  try {
    const values = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(values) ? [...new Set(values.filter(Number.isInteger))] : [];
  } catch {
    return [];
  }
}

async function migrateFavorites() {
  if (localStorage.getItem(MIGRATED_KEY)) return;
  for (const id of storedIds(LEGACY_FAVORITES)) {
    if (id < 1 || id > 2147483647) continue;
    try {
      await api("/api/favorites", { method: "POST", body: { unitid: id } });
    } catch (error) {
      if (![404, 409].includes(error.status)) throw error;
    }
  }
  localStorage.setItem(MIGRATED_KEY, "1");
}

function button(label, action) {
  const control = node("button", label);
  control.type = "button";
  control.className = "button button-outline";
  control.addEventListener("click", async () => {
    control.disabled = true;
    try {
      await action();
    } catch (error) {
      status(error.message);
    } finally {
      control.disabled = false;
    }
  });
  return control;
}

function toggleCompare(id) {
  const ids = storedIds(COMPARE_KEY);
  const next = ids.includes(id) ? ids.filter((value) => value !== id) : [...ids, id];
  if (next.length > 3) throw new Error("Select up to three universities to compare.");
  localStorage.setItem(COMPARE_KEY, JSON.stringify(next));
}

function compareButton(id) {
  const caption = () => storedIds(COMPARE_KEY).includes(id) ? "✓ Added to Compare" : "+ Compare";
  const control = button(caption(), () => {
    toggleCompare(id);
    control.textContent = caption();
    status("");
  });
  return control;
}

function universityCard(school, favoriteIds) {
  const card = node("article");
  card.className = "university-card";
  const meta = node("p", school.latest_rank == null ? "Ranking not available" : `Rank ${rank(school)}`);
  meta.className = "meta";
  card.append(node("h3", school.name), meta);
  if (school.state_code) card.append(node("p", school.state_code));
  let saved = favoriteIds.has(school.id);
  const caption = () => saved ? "♥ Saved" : "♡ Save to Favorites";
  const save = button(caption(), async () => {
    try {
      if (saved) {
        await api(`/api/favorites/${school.id}`, { method: "DELETE" });
      } else {
        await api("/api/favorites", { method: "POST", body: { unitid: school.id } });
      }
    } catch (error) {
      if (saved ? error.status !== 404 : error.status !== 409) throw error;
    }
    saved = !saved;
    save.textContent = caption();
    status(saved ? `Saved ${school.name}.` : `Removed ${school.name} from Favorites.`);
  });
  card.append(save, compareButton(school.id));
  return card;
}

async function setUpExplore() {
  const form = byId("filter-form");
  const results = byId("university-results");
  const { states, metrics_available: available } = await api("/api/university-filters");
  const stateSelect = byId("location-filter");
  stateSelect.replaceChildren(new Option("All States", ""));
  for (const state of states) stateSelect.add(new Option(state, state));

  if (!available) {
    for (const control of form.querySelectorAll("[data-metrics], [name=tuition_type]")) {
      control.disabled = true;
    }
    byId("sort-select").querySelector('[value="tuition-asc"]').disabled = true;
    byId("filter-status").textContent = "Import the institution Scorecard CSV to enable tuition, earnings, state, size, and admission filters.";
  }

  const ranges = [
    ["tuition-filter", "tuition-value", money, "max"],
    ["earnings-filter", "earnings-value", money, "min"],
    ["acceptance-filter", "acceptance-value", (value) => `${value}%`, "max"],
  ];
  function updateLabels() {
    for (const [inputId, outputId, format, defaultEnd] of ranges) {
      const input = byId(inputId);
      byId(outputId).textContent = input.value === input[defaultEnd] ? "Any" : format(input.value);
    }
  }

  let generation = 0;
  async function refresh() {
    const current = ++generation;
    status("Loading universities…");
    const params = Object.fromEntries(new FormData(form));
    params.name = byId("search-input").value.trim();
    params.sort = byId("sort-select").value;
    for (const [inputId, , , defaultEnd] of ranges) {
      const input = byId(inputId);
      if (input.value === input[defaultEnd]) delete params[input.name];
    }
    try {
      const [data, favorites] = await Promise.all([
        api("/api/explore", { params }), api("/api/favorites"),
      ]);
      if (current !== generation) return;
      const ids = new Set(favorites.map((favorite) => favorite.id));
      results.replaceChildren(...data.map((school) => universityCard(school, ids)));
      byId("results-count").textContent = `${data.length} University Results`;
      status(data.length === 200 ? "Showing the first 200 matches." : data.length ? "" : "No universities found.");
    } catch (error) {
      if (current === generation) status(error.message);
    }
  }

  for (const select of [form, byId("search-form")]) {
    select.addEventListener("submit", (event) => { event.preventDefault(); refresh(); });
  }
  form.addEventListener("input", updateLabels);
  form.addEventListener("reset", () => setTimeout(() => { updateLabels(); refresh(); }, 0));
  byId("sort-select").addEventListener("change", refresh);
  updateLabels();
  await refresh();
}

function field(caption, control) {
  const label = node("label", caption);
  label.append(control);
  return label;
}

function favoriteCard(school, reload) {
  const card = node("article");
  card.className = "university-card";
  card.append(node("h3", school.name));
  const note = node("textarea");
  note.maxLength = 500;
  note.value = school.note;
  const priority = node("select");
  for (let value = 1; value <= 5; value++) priority.add(new Option(String(value), value));
  priority.value = school.priority;
  const endpoint = `/api/favorites/${school.id}`;
  const history = node("details");
  const records = node("ul");
  history.append(node("summary", "Priority history"), records);
  async function loadHistory() {
    const entries = await api(`${endpoint}/history`);
    records.replaceChildren(...entries.map((item) =>
      node("li", `${item.old_priority} → ${item.new_priority} · ${item.changed_at}`)));
    if (!entries.length) records.append(node("li", "No priority changes yet."));
  }
  history.addEventListener("toggle", () => {
    if (history.open) loadHistory().catch((error) => status(error.message));
  });
  const editor = node("div");
  editor.className = "favorite-editor";
  editor.append(field("Note", note), field("Priority (5 is highest)", priority),
    button("Save changes", async () => {
      await api(endpoint, { method: "PATCH", body: { note: note.value, priority: Number(priority.value) } });
      if (history.open) await loadHistory();
      status(`Updated ${school.name}.`);
    }),
    button("Remove", async () => {
      await api(endpoint, { method: "DELETE" });
      await reload();
      status(`Removed ${school.name}.`);
    }),
    compareButton(school.id));
  card.append(editor, history);
  return card;
}

function showProgramList(target, programs) {
  target.replaceChildren(...programs.map((program) =>
    node("li", `${program.program_name} · ${program.school_count} schools`)));
  if (!programs.length) target.append(node("li", "No matching programs."));
}

async function setUpFavorites() {
  const list = byId("favorites-list");
  const reload = async () => {
    const schools = await api("/api/favorites");
    list.replaceChildren(...schools.map((school) => favoriteCard(school, reload)));
    if (!schools.length) list.append(node("p", "Save schools on Explore to add them here."));
    byId("favorites-count").textContent = `${schools.length} saved ${schools.length === 1 ? "university" : "universities"}`;
  };
  byId("compare-favorites").addEventListener("click", async (event) => {
    event.preventDefault();
    try {
      const favorites = await api("/api/favorites");
      if (!favorites.length) {
        status("Save a university before comparing.");
        return;
      }
      localStorage.setItem(COMPARE_KEY, JSON.stringify(favorites.slice(0, 3).map((school) => school.id)));
      window.location.assign("/compare");
    } catch (error) {
      status(error.message);
    }
  });
  const form = byId("insights-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button");
    submit.disabled = true;
    try {
      const keyword = new FormData(form).get("keyword");
      const data = await api("/api/favorites/major-insights", { params: { keyword } });
      const count = data.matching_school_count;
      byId("insights-summary").textContent = `${count} saved ${count === 1 ? "school matches" : "schools match"}.`;
      showProgramList(byId("insights-programs"), data.programs);
      status("");
    } catch (error) {
      status(error.message);
    } finally {
      submit.disabled = false;
    }
  });
  await reload();
}

function renderChart(target, schools, series) {
  const entries = schools.flatMap((school) => series.map(([label, key]) => ({
    name: `${school.name}${label ? ` · ${label}` : ""}`, value: school[key],
  })));
  const maximum = Math.max(1, ...entries.map((entry) => Number(entry.value) || 0));
  target.replaceChildren();
  if (!entries.length) target.append(node("p", "Select schools to compare."));
  for (const entry of entries) {
    const row = node("div");
    row.className = "metric-bar";
    row.append(node("span", entry.name), node("strong", entry.value == null ? "Unavailable" : money(entry.value)));
    if (entry.value != null) {
      const meter = node("meter");
      meter.value = Number(entry.value);
      meter.max = maximum;
      meter.setAttribute("aria-label", entry.name);
      row.append(meter);
    }
    target.append(row);
  }
}

async function renderCompare() {
  const ids = storedIds(COMPARE_KEY).slice(0, 3);
  const { schools, shared_programs: shared } = await api("/api/compare/schools", { params: { ids: ids.join(",") } });
  const selected = byId("selected-universities");
  selected.replaceChildren(...schools.map((school) =>
    button(`${school.name} ×`, async () => { toggleCompare(school.id); await renderCompare(); })));
  if (!schools.length) selected.textContent = "No schools selected. Add schools from Explore or Favorites.";

  const header = node("tr");
  for (const title of ["Metric", ...schools.map((school) => school.name)]) {
    const cell = node("th", title);
    cell.scope = "col";
    header.append(cell);
  }
  byId("comparison-head").replaceChildren(header);
  const metrics = [
    ["Latest ranking", rank],
    ["State", (school) => school.state_code ?? "—"],
    ["In-state tuition", (school) => money(school.in_state_tuition)],
    ["Out-of-state tuition", (school) => money(school.out_of_state_tuition)],
    ["Median earnings (10 yr)", (school) => money(school.earnings_10yr)],
    ["Undergraduates", (school) => school.undergraduates?.toLocaleString() ?? "—"],
    ["Acceptance rate", (school) => percent(school.admission_rate)],
    ["Programs", (school) => school.program_count],
    ["Degree levels", (school) => school.degree_level_count],
  ];
  const rows = schools.length ? metrics.map(([label, value]) => {
    const row = node("tr");
    const name = node("th", label);
    name.scope = "row";
    row.append(name, ...schools.map((school) => node("td", value(school))));
    return row;
  }) : [];
  byId("comparison-body").replaceChildren(...rows);
  showProgramList(byId("shared-programs"), shared);
  renderChart(byId("earnings-chart"), schools, [["", "earnings_10yr"]]);
  renderChart(byId("tuition-chart"), schools, [
    ["In-state", "in_state_tuition"], ["Out-of-state", "out_of_state_tuition"],
  ]);
}

async function init() {
  if (document.body.dataset.page !== "compare") await migrateFavorites();
  if (byId("university-results")) await setUpExplore();
  if (byId("favorites-list")) await setUpFavorites();
  if (byId("selected-universities")) await renderCompare();
}

byId("add-university")?.addEventListener("click", () => window.location.assign("/"));
init().catch((error) => status(error.message));
''',
    'static/institution_features.css': r'''.favorite-editor {
  display: flex;
  flex-wrap: wrap;
  gap: .75rem;
  align-items: end;
  margin: .75rem 0;
}
.favorite-editor textarea,
.favorite-editor select {
  display: block;
  margin-top: .25rem;
  border: 1px solid #cbd5e1;
  border-radius: .5rem;
  padding: .5rem;
  font: inherit;
}
.favorite-editor textarea {
  width: min(100%, 28rem);
  min-height: 3.5rem;
}
.favorite-editor label:first-child { flex: 1 1 18rem; }
.insights-panel { margin-top: 1.5rem; }
.metric-chart { display: grid; gap: 1rem; }
.metric-bar { display: grid; grid-template-columns: 1fr auto; gap: .3rem .75rem; }
.metric-bar meter { grid-column: 1 / -1; width: 100%; }
#page-status:empty, #filter-status:empty { display: none; }
''',
    'templates/index.html': r'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Explore Universities | CollegeMatch</title>
  <link rel="stylesheet" href="/static/style.css">
  <script src="/static/script.js?v=integrated-1" defer></script>
  <link rel="stylesheet" href="/static/institution_features.css">
</head>
<body data-page="explore">
  <header class="site-header">
    <a class="brand" href="/" aria-label="CollegeMatch home"><span class="brand-icon">🎓</span> CollegeMatch</a>
    <nav class="main-nav" aria-label="Main navigation">
      <a class="active" aria-current="page" href="/">Explore</a>
      <a href="/compare">Compare</a>
      <a href="/favorites">Favorites</a>
    </nav>
    <div class="avatar" aria-label="User profile placeholder">CM</div>
  </header>

  <div class="explore-layout">
    <aside class="filter-panel" aria-labelledby="filters-title">
      <h2 id="filters-title">Filter Selection</h2>
      <form id="filter-form">
        <fieldset class="filter-group">
          <legend>Tuition Type</legend>
          <div class="segmented">
            <label><input type="radio" name="tuition_type" value="in-state" checked><span>In-State</span></label>
            <label><input type="radio" name="tuition_type" value="out-of-state"><span>Out-of-State</span></label>
          </div>
        </fieldset>
        <div class="filter-group">
          <label for="major-filter">Good For (Major)</label>
          <select id="major-filter" name="major"><option value="">All Majors</option><option>Computer Science</option><option>Engineering</option><option>Biology</option><option>Business</option><option>Nursing</option></select>
        </div>
        <div class="filter-group">
          <label for="tuition-filter">Maximum Annual Tuition</label>
          <div class="range-heading"><span>$0</span><output id="tuition-value" for="tuition-filter">$60,000</output></div>
          <input type="range" id="tuition-filter" name="max_tuition" data-metrics min="0" max="60000" step="1000" value="60000">
        </div>
        <div class="filter-group">
          <label for="earnings-filter">Minimum Median Earnings (10 Years After Entry)</label>
          <div class="range-heading"><output id="earnings-value" for="earnings-filter">$0</output><span>$140,000</span></div>
          <input type="range" id="earnings-filter" name="min_earnings" data-metrics min="0" max="140000" step="5000" value="0">
        </div>
        <div class="filter-group">
          <label for="location-filter">State</label>
          <select id="location-filter" name="location" data-metrics><option value="">All Regions</option><option value="IL">Illinois</option><option value="CA">California</option><option value="MI">Michigan</option><option value="GA">Georgia</option><option value="WA">Washington</option><option value="TX">Texas</option></select>
        </div>
        <div class="filter-group">
          <label for="size-filter">School Size</label>
          <select id="size-filter" name="size" data-metrics><option value="">All Sizes</option><option value="small">Small (under 5,000)</option><option value="medium">Medium (5,000–14,999)</option><option value="large">Large (15,000 or more)</option></select>
        </div>
        <div class="filter-group">
          <label for="acceptance-filter">Maximum Acceptance Rate</label>
          <div class="range-heading"><span>0%</span><output id="acceptance-value" for="acceptance-filter">100%</output></div>
          <input type="range" id="acceptance-filter" name="max_acceptance" data-metrics min="0" max="100" step="1" value="100">
        </div>
        <p id="filter-status" class="muted" role="status"></p>
        <div class="filter-actions">
          <button type="reset" class="button button-outline" id="clear-filters">Clear</button>
          <button type="submit" class="button button-primary" id="apply-filters">Apply Filters</button>
        </div>
      </form>
    </aside>

    <main class="explore-main">
      <div class="section-heading"><div><h1>Explore Universities</h1><p class="muted">Discover colleges that fit your goals.</p></div></div>
      <form id="search-form" class="search-form" role="search">
        <label class="sr-only" for="search-input">Search university by name</label>
        <input type="search" id="search-input" name="name" placeholder="Search by university name..." autocomplete="off">
        <button type="submit" id="search-button" class="button button-primary">Search</button>
      </form>
      <div class="results-toolbar">
        <h2 id="results-count" aria-live="polite">University Results</h2>
        <label class="sort-control" for="sort-select">Sort by:
          <select id="sort-select"><option value="best-match">Best Match</option><option value="name">Name (A–Z)</option><option value="tuition-asc">Tuition: Low to High</option></select>
        </label>
      </div>
      <p id="page-status" class="muted" role="status">University results will appear below when the database is connected.</p>
      <div id="university-results" class="university-grid" aria-live="polite">
        <!-- JavaScript teammate: insert university cards here using real API data. -->
      </div>
    </main>
  </div>
</body>
</html>
''',
    'templates/favorites.html': r'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>My Favorites | CollegeMatch</title>
  <link rel="stylesheet" href="/static/style.css">
  <script src="/static/script.js?v=integrated-1" defer></script>
  <link rel="stylesheet" href="/static/institution_features.css">
</head>
<body data-page="favorites">
  <header class="site-header">
    <a class="brand" href="/"><span class="brand-icon">🎓</span> CollegeMatch</a>
    <nav class="main-nav" aria-label="Main navigation"><a href="/">Explore</a><a href="/compare">Compare</a><a class="active" aria-current="page" href="/favorites">Favorites</a></nav>
    <div class="avatar" aria-label="User profile placeholder">CM</div>
  </header>
  <main class="page-container">
    <div class="section-heading favorites-heading"><div><h1>My Favorites</h1><p id="favorites-count" class="muted">Your saved universities will appear here.</p></div><a class="button button-primary" href="/compare" id="compare-favorites">Compare up to 3 Top Favorites</a></div>
    <p id="page-status" role="status" class="muted"></p>
    <div id="favorites-list" class="favorites-list" aria-live="polite">
      <div class="empty-state"><h2>No favorites yet</h2><p class="muted">Explore universities and save your favorites to see them here.</p><a class="button button-outline" href="/">Explore Universities</a></div>
      <!-- JavaScript teammate: replace this empty state with saved university cards. -->
    </div>
    <section class="panel insights-panel" aria-labelledby="insights-title">
      <h2 id="insights-title">Major Insights</h2>
      <form id="insights-form" class="search-form">
        <label class="sr-only" for="major-insights-keyword">Major keyword</label>
        <input type="search" id="major-insights-keyword" name="keyword" placeholder="Search for a major across your favorites" maxlength="255" required>
        <button type="submit" class="button button-primary">Find Matching Majors</button>
      </form>
      <p id="insights-summary" role="status"></p>
      <ul id="insights-programs"></ul>
    </section>
  </main>
</body>
</html>
''',
    'templates/compare.html': r'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Compare Universities | CollegeMatch</title>
  <link rel="stylesheet" href="/static/style.css">
  <script src="/static/script.js?v=integrated-1" defer></script>
  <link rel="stylesheet" href="/static/institution_features.css">
</head>
<body data-page="compare">
  <header class="site-header">
    <a class="brand" href="/"><span class="brand-icon">🎓</span> CollegeMatch</a>
    <nav class="main-nav" aria-label="Main navigation"><a href="/">Explore</a><a class="active" aria-current="page" href="/compare">Compare</a><a href="/favorites">Favorites</a></nav>
    <div class="avatar" aria-label="User profile placeholder">CM</div>
  </header>
  <main class="page-container">
    <div class="section-heading"><div><h1>Compare Universities</h1><p class="muted">Review your selected schools side by side.</p></div></div>
    <div class="selection-bar"><strong>Comparing:</strong><div id="selected-universities" class="chip-list"><span class="muted">No universities selected yet.</span></div><button type="button" id="add-university" class="button button-soft">+ Add University</button></div>
    <p class="muted" id="page-status" role="status"></p>
    <div class="compare-layout">
      <section class="panel" aria-labelledby="comparison-title">
        <h2 id="comparison-title">Comparison Metrics</h2>
        <div class="table-scroll"><table class="comparison-table" id="comparison-table"><thead id="comparison-head"><tr><th scope="col">Metric</th><th scope="col">Select universities to compare</th></tr></thead><tbody id="comparison-body"></tbody></table></div>
      </section>
      <div class="chart-stack">
        <section class="panel"><h2>Median Earnings (10 Years After Entry)</h2><div id="earnings-chart" class="metric-chart"></div></section>
        <section class="panel"><h2>Annual Tuition Cost Comparison</h2><div id="tuition-chart" class="metric-chart"></div></section>
      </div>
    </div>
    <section class="panel insights-panel"><h2>Shared Programs</h2><ul id="shared-programs"></ul></section>
  </main>
</body>
</html>
''',
}


REGISTRATIONS = (
    ("favorites_features", "register_favorites_features"),
    ("institution_features", "register_institution_features"),
)


def updated_app(source):
    tree = ast.parse(source)
    names = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    if not {"db_connection", "universities"} <= names:
        raise ValueError("Expected the CollegeMatch app.py with db_connection() and universities().")
    calls = {
        node.value.func.id for node in tree.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    }
    imports = [
        f"from {module} import {function}\n{function}(app, db_connection)\n"
        for module, function in REGISTRATIONS if function not in calls
    ]
    if not imports:
        return source
    lines = source.splitlines(keepends=True)
    guard = next(
        (node.lineno - 1 for node in tree.body
         if isinstance(node, ast.If) and "__main__" in ast.get_source_segment(source, node.test)),
        len(lines),
    )
    lines.insert(guard, "\n" + "\n".join(imports) + "\n")
    output = "".join(lines)
    ast.parse(output)
    return output


def write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as target:
        temporary = Path(target.name)
        try:
            target.write(content)
            target.flush()
            temporary.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def install(project, scorecard, mysql):
    if not (project / "app.py").is_file():
        project = project / "CollegeMatch"
    app_path = project / "app.py"
    changes = {project / name: source for name, source in FILES.items()}
    changes[app_path] = updated_app(app_path.read_text(encoding="utf-8"))
    for page in ("index", "favorites", "compare"):
        if not (project / "templates" / f"{page}.html").is_file():
            raise ValueError(f"Missing templates/{page}.html in {project}.")

    namespace = {"__name__": "_college_match_installer"}
    exec(compile(FILES["import_institution_metrics.py"], "import_institution_metrics.py", "exec"), namespace)
    path = scorecard or namespace["DEFAULT_SCORECARD"]
    if not path.is_file():
        if scorecard is not None:
            raise ValueError(f"Scorecard CSV not found: {path}")
        alternative = Path.home() / "Downloads" / path.name
        if alternative.is_file():
            path = alternative
        else:
            print("Scorecard CSV not found in Downloads. Institution filters will require it.")
            print("Rerun with --scorecard /full/path/to/Most-Recent-Cohorts-Institution.csv.")
            path = None

    if path:
        print(f"Importing institution metrics from {path}", flush=True)
    namespace["import_metrics"](
        path, mysql or namespace["MYSQL"], FILES["institution_metrics.sql"],
        extra_sql=FILES["favorites_features.sql"],
    )
    updates = [
        (destination, source) for destination, source in changes.items()
        if not destination.exists() or destination.read_text(encoding="utf-8") != source
    ]
    if updates:
        backup = Path(tempfile.mkdtemp(prefix=".collegematch-ui-backup-", dir=project))
        for destination, _ in updates:
            if destination.exists():
                write_file(backup / destination.relative_to(project), destination.read_text(encoding="utf-8"))
        for destination, source in updates:
            write_file(destination, source)
        print(f"Original files backed up in {backup}.")
    print("CollegeMatch updated. Restart Flask and reload Explore, Favorites, and Compare.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--scorecard", type=Path)
    parser.add_argument("--mysql", type=Path)
    args = parser.parse_args()
    try:
        install(
            args.project.expanduser().resolve(),
            args.scorecard.expanduser() if args.scorecard else None,
            args.mysql.expanduser() if args.mysql else None,
        )
    except (OSError, SyntaxError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"CollegeMatch update incomplete: {error}\n")


if __name__ == "__main__":
    main()
