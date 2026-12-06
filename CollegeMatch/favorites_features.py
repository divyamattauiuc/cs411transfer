"""Persisted favorites, comparisons, and major insights for CollegeMatch."""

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
