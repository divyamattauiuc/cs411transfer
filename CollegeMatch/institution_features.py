"""University filters and side-by-side comparison backed by Scorecard data."""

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
