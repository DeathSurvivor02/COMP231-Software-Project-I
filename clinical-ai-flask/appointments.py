
# ============================================================
# CLINICAL AI SUITE - APPOINTMENTS AND SCHEDULING
# COMP231 - Software Development Project I
#
# Nick - Front Desk Operations and Scheduling
# Sienna - Front Desk Authentication and RBAC
# ============================================================

import os
from datetime import datetime
from flask import Blueprint, jsonify, request
import mysql.connector

from auth import role_required, ROLE_FRONTDESK


appointments_bp = Blueprint("appointments", __name__)


# ============================================================
# DATABASE CONNECTION
# ============================================================

def get_db_connection():

    return mysql.connector.connect(
        host=os.environ.get("MYSQL_HOST", "localhost"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "root"),
        password=os.environ["MYSQL_PASSWORD"],
        database=os.environ.get(
            "MYSQL_DATABASE", "scribeflow_db"
        )
    )


# ============================================================
# LIST APPOINTMENTS
# ============================================================

@appointments_bp.route("/api/appointments", methods=["GET"])
@role_required(ROLE_FRONTDESK)
def list_appointments():

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:

        cursor.execute("SELECT * FROM appointments")

        appts = cursor.fetchall()

        return jsonify(appts)

    finally:

        cursor.close()
        conn.close()


# ============================================================
# CREATE APPOINTMENT
# ============================================================

@appointments_bp.route("/api/appointments", methods=["POST"])
@role_required(ROLE_FRONTDESK)
def schedule_appointment():

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "JSON object required"}), 400

    required = (
        "patient_name",
        "clinician",
        "datetime"
    )

    missing = [
        field for field in required
        if not data.get(field)
    ]

    if missing:

        return jsonify({
            "error": f"Missing fields: {', '.join(missing)}"
        }), 400

    try:

        dt = datetime.fromisoformat(
            data["datetime"]
        ).strftime("%Y-%m-%d %H:%M:%S")

    except (ValueError, TypeError):

        return jsonify({
            "error": "datetime must be ISO 8601 (YYYY-MM-DDTHH:MM)"
        }), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:

        # Check appointment conflicts

        cursor.execute(
            """
            SELECT id FROM appointments
            WHERE clinician = %s
            AND datetime = %s
            AND status = 'scheduled'
            """,
            (data["clinician"], dt)
        )

        if cursor.fetchone():

            return jsonify({
                "error": "Clinician already booked at that time"
            }), 409

        # Create new appointment

        cursor.execute(
            """
            INSERT INTO appointments
            (patient_name, clinician, datetime, reason, status)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                data["patient_name"],
                data["clinician"],
                dt,
                data.get("reason", ""),
                "scheduled"
            )
        )

        new_id = cursor.lastrowid

        conn.commit()

        cursor.execute(
            "SELECT * FROM appointments WHERE id = %s",
            (new_id,)
        )

        return jsonify(cursor.fetchone()), 201

    finally:

        cursor.close()
        conn.close()


# ============================================================
# RESCHEDULE APPOINTMENT
# ============================================================

@appointments_bp.route(
    "/api/appointments/<int:appt_id>",
    methods=["PATCH"]
)
@role_required(ROLE_FRONTDESK)
def reschedule_appointment(appt_id):

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:

        cursor.execute(
            "SELECT * FROM appointments WHERE id = %s",
            (appt_id,)
        )

        appt = cursor.fetchone()

        if not appt:

            return jsonify({
                "error": "Appointment not found"
            }), 404

        if appt["status"] == "cancelled":

            return jsonify({
                "error": "Cannot reschedule a cancelled appointment"
            }), 409

        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({"error": "JSON object required"}), 400

        new_dt = data.get("datetime")

        if not new_dt:

            return jsonify({
                "error": "datetime is required"
            }), 400

        try:

            new_dt = datetime.fromisoformat(
                new_dt
            ).strftime("%Y-%m-%d %H:%M:%S")

        except (ValueError, TypeError):

            return jsonify({
                "error": "datetime must be ISO 8601"
            }), 400

        # Check scheduling conflicts

        cursor.execute(
            """
            SELECT id FROM appointments
            WHERE clinician = %s
            AND datetime = %s
            AND status = 'scheduled'
            AND id != %s
            """,
            (
                appt["clinician"],
                new_dt,
                appt_id
            )
        )

        if cursor.fetchone():

            return jsonify({
                "error": "Clinician already booked at that time"
            }), 409

        cursor.execute(
            """
            UPDATE appointments
            SET datetime = %s, reason = %s
            WHERE id = %s
            """,
            (
                new_dt,
                data.get("reason", appt["reason"]),
                appt_id
            )
        )

        conn.commit()

        cursor.execute(
            "SELECT * FROM appointments WHERE id = %s",
            (appt_id,)
        )

        return jsonify(cursor.fetchone())

    finally:

        cursor.close()
        conn.close()


# ============================================================
# CANCEL APPOINTMENT
# ============================================================

@appointments_bp.route(
    "/api/appointments/<int:appt_id>",
    methods=["DELETE"]
)
@role_required(ROLE_FRONTDESK)
def cancel_appointment(appt_id):

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:

        cursor.execute(
            "SELECT * FROM appointments WHERE id = %s",
            (appt_id,)
        )

        appt = cursor.fetchone()

        if not appt:

            return jsonify({
                "error": "Appointment not found"
            }), 404

        cursor.execute(
            """
            UPDATE appointments
            SET status = 'cancelled'
            WHERE id = %s
            """,
            (appt_id,)
        )

        conn.commit()

        cursor.execute(
            "SELECT * FROM appointments WHERE id = %s",
            (appt_id,)
        )

        return jsonify(cursor.fetchone())

    finally:

        cursor.close()
        conn.close()


# ============================================================
# FRONT DESK - TODAY'S QUEUE
# ============================================================

@appointments_bp.route(
    "/api/appointments/queue",
    methods=["GET"]
)
@role_required(ROLE_FRONTDESK)
def receptionist_queue():

    today = datetime.now().date()

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:

        cursor.execute(
            """
            SELECT * FROM appointments
            WHERE status = 'scheduled'
            AND DATE(datetime) = %s
            ORDER BY datetime
            """,
            (today,)
        )

        queue = cursor.fetchall()

        return jsonify(queue)

    finally:

        cursor.close()
        conn.close()
