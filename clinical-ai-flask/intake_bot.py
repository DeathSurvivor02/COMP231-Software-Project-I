# ============================================================
# CLINICAL AI SUITE - CONVERSATIONAL INTAKE & RECEPTIONIST BOT
# COMP231 - Software Development Project I (Group 1)
#
# Module Owner: Tanzeef Ahamed (@TanzeefAhamed)
# Responsibilities:
#   - Iteration 1 (Story 1.4): Guided symptom & medical history
#     intake questions, response handling, input validation, and
#     strict medical governance (no diagnosis/prescriptions).
#   - Iteration 2 (Story 4 — AI Receptionist Integration):
#     * Persists all appointments strictly via Nick's MySQL module
#       (appointments.get_db_connection / scribeflow_db.appointments)
#       and returns an explicit error if MySQL is unavailable
#       (never confirms unsaved in-memory appointments).
#     * Enforces patient-level appointment isolation and restricts
#       the clinic-wide Front Desk queue to authorized staff roles.
#     * Provides accurate answers about supported appointment
#       features, clinic FAQs, open slots, and scheduled bookings,
#       while explicitly handling unsupported requests.
# ============================================================
from auth import (
    role_required,
    can_access_current_patient,
    ROLE_PATIENT,
    ROLE_CLINICIAN,
    ROLE_FRONTDESK
)

from datetime import datetime, timedelta
import re
from uuid import uuid4
from flask import Blueprint, jsonify, request, session

import appointments as appointments_store
import patient_intake as patient_intake_store

intake_bot_bp = Blueprint("intake_bot", __name__)

# In-memory store for chat sessions and finalized intake summaries
_sessions = {}
_intake_records = []
_next_intake_id = [1]

STAFF_ROLES = {ROLE_FRONTDESK}

INTAKE_STEPS = [
    "patient_name",
    "chief_complaint",
    "duration_severity",
    "associated_symptoms",
    "medical_history",
    "completed",
]

INTAKE_PROMPTS = {
    "patient_name": (
        "Hello! I'm the Clinical AI Intake Assistant. I'll ask a few quick "
        "questions to prepare a summary for your clinician before your visit. "
        "First, what is your full name?"
    ),
    "chief_complaint": (
        "Thank you, {patient_name}. What main symptoms or health concerns are "
        "bringing you in for your visit today?"
    ),
    "duration_severity": (
        "Got it. How long have you been experiencing these symptoms, and how "
        "severe do they feel (for example, mild/moderate/severe or 1-10)?"
    ),
    "associated_symptoms": (
        "Thank you. Are you noticing any additional symptoms such as fever, "
        "chills, chest pain, or shortness of breath? (You can say 'none' if not.)"
    ),
    "medical_history": (
        "Almost done! Do you have any relevant past medical history, current "
        "medications, or allergies we should note for the clinician? "
        "(Say 'none' if none apply.)"
    ),
}

CLINIC_CLINICIANS = [
    {"name": "Dr. Chen", "specialty": "General Physician"},
    {"name": "Dr. Patel", "specialty": "Cardiology"},
    {"name": "Dr. Rivera", "specialty": "Neurology"},
]

KNOWN_CLINICIAN_SURNAMES = {"chen", "patel", "rivera"}

CLINIC_FAQS = {
    "hours": (
        "Our clinic is open Monday to Friday from 8:00 AM to 6:00 PM, and "
        "Saturday from 9:00 AM to 2:00 PM. We are closed on Sundays."
    ),
    "location": (
        "We are located at 120 Progress Ave, Suite 200, Scarborough, ON "
        "(Centennial Health Campus). Free patient parking is available in Lot B."
    ),
    "doctors": (
        "Our available clinicians are Dr. Chen (General Physician), "
        "Dr. Patel (Cardiology), and Dr. Rivera (Neurology)."
    ),
    "policy": (
        "Please arrive 10 minutes before your scheduled appointment with a "
        "photo ID and health card. You may reschedule or cancel free of charge "
        "at least 24 hours in advance."
    ),
    "privacy": (
        "This Clinical AI Suite prototype runs strictly on synthetic test data "
        "with role-based access control. AI-generated summaries are always "
        "reviewed by an authorized clinician."
    ),
}

SUPPORTED_FEATURES_SUMMARY = (
    "Here is what the AI Receptionist supports:\n"
    "1. Check clinician availability & open slots (Dr. Chen — General, "
    "Dr. Patel — Cardiology, Dr. Rivera — Neurology).\n"
    "2. Book in-clinic consultations (Mon–Fri 8:00 AM–6:00 PM, Sat 9:00 AM–2:00 PM).\n"
    "3. Check your own scheduled appointments (clinic-wide Front Desk queue "
    "lookup is restricted to authorized clinic staff).\n"
    "4. Reschedule or cancel your own scheduled appointment (e.g., 'cancel #1' "
    "or 'reschedule #1 to tomorrow at 2:00 PM').\n"
    "5. Answer routine clinic FAQs (hours, location, parking, arrival policy).\n\n"
    "Unsupported requests: viewing/modifying another patient's bookings, "
    "medical advice/diagnoses, prescription refills, emergencies (call 911), "
    "surgeries/imaging/labs/telehealth, billing/insurance claims, and record exports."
)

MEDICAL_ADVICE_PATTERNS = [
    r"\b(diagnose\s+me|can\s+you\s+diagnose|please\s+diagnose|give\s+(me\s+)?a\s+diagnosis|what\s+is\s+(my|the|your)\s+diagnosis)\b",
    r"\bwhat\s+(disease|illness|condition|infection)\b",
    r"\bwhat('s|\s+is)\s+wrong\s+with\s+me\b",
    r"\bdo\s+i\s+have\b",
    r"\bcould\s+(it|this)\s+be\b",
    r"\bis\s+(this|it)\s+(covid|flu|asthma|pneumonia|bronchitis|cancer|serious)\b",
    r"\b(can\s+you\s+prescribe|please\s+prescribe|prescribe\s+(me|something|anything|med|antibiotic)|write\s+(me\s+)?a\s+prescription|need\s+a\s+prescription|give\s+(me\s+)?a\s+prescription)\b",
    r"\b(refill|renew)\s+(my\s+)?(prescription|meds|medication|inhaler|pills?)\b",
    r"\bwhat\s+(medicine|medication|meds|drug|pill|antibiotic)s?\b",
    r"\bshould\s+i\s+take\b",
    r"\bcan\s+i\s+take\b",
    r"\bwhat\s+dosage\b",
    r"\bgive\s+me\s+antibiotic(s)?\b",
    r"\bmedical\s+advice\b",
    r"\bwhat\s+treatment\b",
    r"\btriage\s+me\b",
    r"\bshould\s+i\s+go\s+to\s+(the\s+)?(er|emergency|hospital)\b",
    r"\b(interpret|explain|read)\s+(my\s+)?(lab|blood|test)\s+results?\b",
    r"\bare\s+my\s+(lab|blood|test)\s+results?\s+normal\b",
]

EMERGENCY_PATTERNS = [
    r"\bemergency\s+(appointment|slot|visit|booking)\b",
    r"\b(call|need)\s+(an?\s+)?(ambulance|911)\b",
    r"\bheart\s+attack\b",
    r"\bstroke\b",
    r"\bsevere\s+bleeding\b",
    r"\bcan'?t\s+breathe\b",
    r"\bunconscious\b",
    r"\bsuicid(al|e)\b",
]

UNSUPPORTED_SERVICE_PATTERN = re.compile(
    r"\b(mri|x[- ]?ray|ct\s*scan|ultrasound|imaging|surgery|operation|"
    r"blood\s*(test|work|draw)|lab\s*(test|work|draw)|dental|dentist|"
    r"eye\s*exam|optometr\w*|vaccin\w*|flu\s*shot|immunization|"
    r"telehealth|video\s*(call|visit|consult\w*)|zoom|virtual\s*(visit|appointment)|"
    r"home\s*visit|house\s*call|walk[- ]?in)\b",
    re.IGNORECASE,
)

UNSUPPORTED_SPECIALTY_PATTERN = re.compile(
    r"\b(dermatolog\w*|pediatric\w*|psychiatr\w*|psycholog\w*|therap\w*|"
    r"orthoped\w*|gynecolog\w*|obgyn|oncolog\w*|ophthalmolog\w*|urolog\w*|"
    r"podiatr\w*|chiropract\w*|physiotherap\w*)\b",
    re.IGNORECASE,
)

UNSUPPORTED_BILLING_OR_RECORDS_PATTERN = re.compile(
    r"\b(pay\s+(my\s+)?bill|billing|invoice|payment|credit\s*card|refund|"
    r"copay|how\s+much\s+does|cost\s+of|price\s+of|insurance\s+claim|submit\s+claim|"
    r"soap\s*notes?|medical\s*records?|patient\s*chart|"
    r"(download|export|send|email)\s+(my\s+)?(notes?|records?|summary|results?)|"
    r"(text|sms|email)\s+(me|reminder)|call\s+me|phone\s+call|voip|"
    r"(reset|change)\s+(my\s+)?password)\b",
    re.IGNORECASE,
)

DR_MENTION_PATTERN = re.compile(r"\bdr\.?\s+([a-z]+)\b", re.IGNORECASE)
IGNORED_DR_TOKENS = {
    "appointment", "appointments", "visit", "visits", "today", "tomorrow",
    "please", "for", "at", "on", "with", "is", "are", "available",
}

DURATION_OR_SEVERITY_HINTS = re.compile(
    r"(\b\d+\s*(hour|hr|hrs|day|days|week|weeks|wk|wks|month|months|mo|year|years|yr|yrs)\b"
    r"|\b(today|yesterday|tonight|morning|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday|since|ago|week|days|hours)\b"
    r"|\b(mild|moderate|severe|light|slight|medium|intense|extreme|manageable|bearable|worsening|improving)\b"
    r"|\b([1-9]|10)\s*/\s*10\b"
    r"|\b([1-9]|10)\s*(out\s+of\s+10)\b"
    r"|\b(severity|level|scale)\s*[:\-]?\s*([1-9]|10)\b)",
    re.IGNORECASE,
)

VAGUE_NON_ANSWERS = {
    "hi", "hello", "hey", "ok", "okay", "yes", "yeah", "yep",
    "idk", "dunno", "not sure", "unsure", "maybe", "stuff",
    "things", "bad", "sick", "pain", "hurt", "hurts", "test",
    "asdf", "qwerty", "lol", "help", "?", "??", "???",
}

NONE_EQUIVALENTS = {
    "no", "none", "nope", "nothing", "n/a", "na", "nil",
    "no other symptoms", "no additional symptoms",
    "no allergies", "no medications", "no history", "none apply",
}


def _now_label():
    return datetime.now().strftime("%I:%M %p").lstrip("0")


def _parse_any_datetime(value):
    """Parse datetime values from MySQL ('YYYY-MM-DD HH:MM:SS') or ISO strings."""
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _normalize_storage_datetime(dt):
    """Match Nick's MySQL DATETIME string format ('YYYY-MM-DD HH:MM:SS')."""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _format_display_datetime(value):
    dt = _parse_any_datetime(value)
    if not dt:
        return str(value)
    return dt.strftime("%a, %b %d, %Y at %I:%M %p").replace(" 0", " ")


def _validate_appointment_datetime(dt):
    """Validate that a requested appointment time is in the future and during clinic hours."""
    now = datetime.now()
    if dt < now - timedelta(minutes=1):
        return (
            "Appointments cannot be booked or moved to a date/time in the past. "
            "Please pick an upcoming slot during clinic hours."
        )

    weekday = dt.weekday()  # 0=Mon .. 5=Sat, 6=Sun
    if weekday == 6:
        return (
            "Our clinic is closed on Sundays. Please choose Monday–Friday "
            "(8:00 AM – 6:00 PM) or Saturday (9:00 AM – 2:00 PM)."
        )

    minutes_of_day = dt.hour * 60 + dt.minute
    if weekday == 5:
        if minutes_of_day < 9 * 60 or minutes_of_day >= 14 * 60:
            return (
                "Saturday hours are 9:00 AM to 2:00 PM. Please choose a time "
                "between 9:00 AM and 1:59 PM on Saturday, or a weekday slot."
            )
    else:
        if minutes_of_day < 8 * 60 or minutes_of_day >= 18 * 60:
            return (
                "Weekday hours are 8:00 AM to 6:00 PM (Mon–Fri). Please choose "
                "a time within clinic operating hours."
            )
    return ""


# ============================================================
# STRICT MYSQL APPOINTMENT PERSISTENCE (NO SILENT FALLBACK)
# ============================================================

def _db_unavailable_msg():
    return (
        "Unable to connect to the clinic appointment database (MySQL). "
        "No appointment changes were saved. Please try again when MySQL is running "
        "or contact Front Desk staff."
    )


def _schema_or_db_error_msg(exc):
    errno = getattr(exc, "errno", None)
    text = str(exc).lower()
    if errno == 1146 or "doesn't exist" in text or "no such table" in text:
        return (
            "Appointment ownership schema is not initialized (missing 'appointment_owners' table). "
            "Please run clinical-ai-flask/sql/schema.sql to set up the database."
        )
    return _db_unavailable_msg()


def _normalize_appt_row(row, owner_patient_id=None):
    dt = _parse_any_datetime(row.get("datetime"))
    resolved_pid = owner_patient_id if owner_patient_id is not None else row.get("patient_id")
    return {
        "id": row["id"],
        "patient_name": row["patient_name"],
        "patient_id": resolved_pid,
        "clinician": row["clinician"],
        "datetime": _normalize_storage_datetime(dt) if dt else str(row.get("datetime", "")),
        "reason": row.get("reason") or "",
        "status": row.get("status") or "scheduled",
    }


def _fetch_appointments():
    """Read appointments strictly from Nick's MySQL database (+ ownership mapping)."""
    if not hasattr(appointments_store, "get_db_connection"):
        return None, "mysql_unavailable"

    conn = None
    cursor = None
    try:
        conn = appointments_store.get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT id, patient_name, clinician, datetime, reason, status "
            "FROM appointments ORDER BY id"
        )
        raw_rows = cursor.fetchall()

        owners_map = {}
        try:
            cursor.execute("SELECT appointment_id, patient_id FROM appointment_owners")
            for owner_row in cursor.fetchall():
                owners_map[owner_row["appointment_id"]] = owner_row["patient_id"]
        except Exception:
            pass

        rows = [_normalize_appt_row(r, owners_map.get(r["id"])) for r in raw_rows]
        return rows, "mysql"
    except Exception:
        return None, "mysql_unavailable"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _insert_appointment(patient_name, clinician, dt, reason, patient_id=None):
    """Insert a scheduled appointment strictly into Nick's MySQL database."""
    if not hasattr(appointments_store, "get_db_connection"):
        return None, _db_unavailable_msg(), 503, "mysql_unavailable"

    db_dt_str = _normalize_storage_datetime(dt)
    conn = None
    cursor = None
    try:
        conn = appointments_store.get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT id FROM appointments "
            "WHERE LOWER(clinician) = LOWER(%s) AND datetime = %s AND status = 'scheduled'",
            (clinician, db_dt_str),
        )
        if cursor.fetchone():
            return (
                None,
                f"{clinician} is already booked at that time. Please pick another slot.",
                409,
                "mysql",
            )

        cursor.execute(
            "INSERT INTO appointments (patient_name, clinician, datetime, reason, status) "
            "VALUES (%s, %s, %s, %s, %s)",
            (patient_name, clinician, db_dt_str, reason, "scheduled"),
        )
        new_id = cursor.lastrowid

        if patient_id is not None:
            cursor.execute(
                "INSERT INTO appointment_owners (appointment_id, patient_id) "
                "VALUES (%s, %s) ON DUPLICATE KEY UPDATE patient_id = VALUES(patient_id)",
                (new_id, int(patient_id)),
            )

        conn.commit()
        cursor.execute(
            "SELECT id, patient_name, clinician, datetime, reason, status "
            "FROM appointments WHERE id = %s",
            (new_id,),
        )
        row = cursor.fetchone()
        return _normalize_appt_row(row, int(patient_id) if patient_id is not None else None), "", 201, "mysql"
    except Exception as exc:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return None, _schema_or_db_error_msg(exc), 503, "mysql_unavailable"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _assign_appointment_owner(appt_id, patient_id):

    conn = None
    cursor = None

    try:

        conn = appointments_store.get_db_connection()

        cursor = conn.cursor(dictionary=True)

        cursor.execute(
            "SELECT id FROM appointments WHERE id = %s FOR UPDATE",
            (appt_id,)
        )

        if not cursor.fetchone():

            return False, "Appointment not found.", 404

        cursor.execute(
            """
            SELECT patient_id
            FROM appointment_owners
            WHERE appointment_id = %s
            """,
            (appt_id,)
        )

        existing_owner = cursor.fetchone()

        if existing_owner:

            if int(existing_owner["patient_id"]) == int(patient_id):

                return True, "", 200

            return False, "Appointment already belongs to another patient.", 409

        cursor.execute(
            """
            INSERT INTO appointment_owners
            (appointment_id, patient_id)
            VALUES (%s, %s)
            """,
            (appt_id, int(patient_id))
        )

        conn.commit()

        return True, "", 200

    except Exception as exc:

        if conn is not None:

            try:
                conn.rollback()
            except Exception:
                pass

        return False, _schema_or_db_error_msg(exc), 503

    finally:

        if cursor is not None:
            cursor.close()

        if conn is not None:
            conn.close()


def _update_appointment_datetime(appt_id, new_dt):
    """Reschedule an existing appointment strictly in Nick's MySQL database."""
    if not hasattr(appointments_store, "get_db_connection"):
        return None, _db_unavailable_msg(), 503, "mysql_unavailable"

    db_dt_str = _normalize_storage_datetime(new_dt)
    conn = None
    cursor = None
    try:
        conn = appointments_store.get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT id, patient_name, clinician, datetime, reason, status "
            "FROM appointments WHERE id = %s",
            (appt_id,),
        )
        target = cursor.fetchone()
        if not target:
            return None, "Appointment not found.", 404, "mysql"
        if target["status"] == "cancelled":
            return None, "Cannot reschedule a cancelled appointment.", 409, "mysql"

        cursor.execute(
            "SELECT id FROM appointments "
            "WHERE id <> %s AND LOWER(clinician) = LOWER(%s) AND datetime = %s AND status = 'scheduled'",
            (appt_id, target["clinician"], db_dt_str),
        )
        if cursor.fetchone():
            return (
                None,
                f"{target['clinician']} already has another booking at that time.",
                409,
                "mysql",
            )

        cursor.execute("UPDATE appointments SET datetime = %s WHERE id = %s", (db_dt_str, appt_id))
        conn.commit()
        cursor.execute(
            "SELECT id, patient_name, clinician, datetime, reason, status "
            "FROM appointments WHERE id = %s",
            (appt_id,),
        )
        updated = cursor.fetchone()
        return _normalize_appt_row(updated), "", 200, "mysql"
    except Exception:
        return None, _db_unavailable_msg(), 503, "mysql_unavailable"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _cancel_appointment_record(appt_id):
    """Cancel an appointment strictly in Nick's MySQL database."""
    if not hasattr(appointments_store, "get_db_connection"):
        return None, _db_unavailable_msg(), 503, "mysql_unavailable"

    conn = None
    cursor = None
    try:
        conn = appointments_store.get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT id, patient_name, clinician, datetime, reason, status "
            "FROM appointments WHERE id = %s",
            (appt_id,),
        )
        target = cursor.fetchone()
        if not target:
            return None, "Appointment not found.", 404, "mysql"
        if target["status"] == "cancelled":
            return None, f"Appointment #{appt_id} is already cancelled.", 409, "mysql"

        cursor.execute("UPDATE appointments SET status = 'cancelled' WHERE id = %s", (appt_id,))
        conn.commit()
        cursor.execute(
            "SELECT id, patient_name, clinician, datetime, reason, status "
            "FROM appointments WHERE id = %s",
            (appt_id,),
        )
        updated = cursor.fetchone()
        return _normalize_appt_row(updated), "", 200, "mysql"
    except Exception:
        return None, _db_unavailable_msg(), 503, "mysql_unavailable"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# ============================================================
# ROLE-BASED ACCESS & PATIENT ISOLATION HELPERS
# ============================================================

def _get_auth_context():
    """Resolve current user's Flask session role and patient identity."""
    role = None
    user_id = None
    try:
        role = session.get("role")
        user_id = session.get("user_id")
    except RuntimeError:
        pass

    role_norm = str(role).lower().strip() if role else ""
    if role_norm in STAFF_ROLES:
        return {
            "role": role_norm,
            "user_id": user_id,
            "is_staff": True,
            "is_authenticated_patient": False,
            "patient_name": "",
        }

    if role_norm == "patient" and user_id is not None:
        patient_name = ""
        try:
            patient = patient_intake_store.find_patient_by_id(int(user_id))
            if patient:
                patient_name = f"{patient['first_name']} {patient['last_name']}".strip()
        except (TypeError, ValueError):
            pass
        if not patient_name:
            patient_name = f"Patient #{user_id}"
        return {
            "role": "patient",
            "user_id": user_id,
            "is_staff": False,
            "is_authenticated_patient": True,
            "patient_name": patient_name,
        }

    return {
        "role": "anonymous",
        "user_id": None,
        "is_staff": False,
        "is_authenticated_patient": False,
        "patient_name": "",
    }


def _can_access_appointment(appt, state, auth):
    if auth["is_staff"]:
        return True
    if auth["is_authenticated_patient"]:
        owner_id = appt.get("patient_id")
        return owner_id is not None and str(owner_id) == str(auth["user_id"])
    return False


def _visible_appointments_for_caller(all_appts, state, auth):
    if not all_appts:
        return []
    if auth["is_staff"]:
        return list(all_appts)
    return [a for a in all_appts if _can_access_appointment(a, state, auth)]


def _check_booking_identity(requested_name, state, auth):
    """Ensure patients cannot book appointments under another patient's name."""
    cleaned = (requested_name or "").strip()
    if auth["is_staff"]:
        return True, cleaned, ""

    if auth["is_authenticated_patient"]:
        own_name = auth["patient_name"]
        if cleaned and cleaned.lower() != own_name.lower():
            return (
                False,
                "",
                f"Access Denied: You can only book appointments for your own account ({own_name}).",
            )
        return True, own_name, ""

    bound_name = state.get("bound_patient_name", "")
    if bound_name and cleaned and cleaned.lower() != bound_name.lower():
        return (
            False,
            "",
            f"Access Denied: This session is bound to {bound_name}. "
            "You cannot book appointments for another patient.",
        )
    return True, cleaned, ""


def _mentions_other_patient(text, all_appts, state, auth):
    """Return True if a non-staff user explicitly names another patient in the DB."""
    if auth["is_staff"] or not all_appts:
        return False
    lowered = text.lower()
    for appt in all_appts:
        pname = appt["patient_name"].strip()
        if pname and pname.lower() in lowered and not _can_access_appointment(appt, state, auth):
            return True
    return False


# ============================================================
# SESSION & VALIDATION HELPERS
# ============================================================

def _new_session_state():
    return {
        "mode": "intake",
        "intake_step": "patient_name",
        "intake_data": {
            "patient_name": "",
            "chief_complaint": "",
            "duration_severity": "",
            "associated_symptoms": "",
            "medical_history": "",
        },
        "intake_submitted": False,
        "intake_record_id": None,
        "booking_draft": {
            "active": False,
            "step": None,
            "patient_name": "",
            "clinician": "",
            "datetime": "",
            "reason": "",
        },
        "owned_appointment_ids": [],
        "bound_patient_name": "",
        "last_receipt": None,
        "messages": [
            {
                "sender": "bot",
                "mode": "intake",
                "text": INTAKE_PROMPTS["patient_name"],
                "timestamp": _now_label(),
                "tag": "Guided Intake",
            }
        ],
    }


def _get_session_id(data=None):
    """Prevent access to other users' chatbot sessions."""

    if "bot_session_id" not in session:

        session["bot_session_id"] = str(uuid4())

    return (
        f"{session['user_id']}:"
        f"{session['bot_session_id']}"
    )

def _get_state(session_id):
    if session_id not in _sessions:
        _sessions[session_id] = _new_session_state()
    return _sessions[session_id]


def _append_message(state, sender, text, mode, tag=None):
    msg = {
        "sender": sender,
        "mode": mode,
        "text": text,
        "timestamp": _now_label(),
    }
    if tag:
        msg["tag"] = tag
    state["messages"].append(msg)
    return msg


def _is_medical_advice_request(text):
    lowered = text.lower()
    return any(re.search(pattern, lowered) for pattern in MEDICAL_ADVICE_PATTERNS)


def _is_emergency_request(text, mode="receptionist"):
    lowered = text.lower()
    if any(re.search(pattern, lowered) for pattern in EMERGENCY_PATTERNS):
        return True
    if mode == "receptionist" and re.search(r"\b(chest\s+pain|difficulty\s+breathing|shortness\s+of\s+breath)\b", lowered):
        if not re.search(r"\b(no|not|denies|without)\b", lowered):
            return True
    return False


def _has_meaningful_letters(text):
    letters = re.findall(r"[a-zA-Z]", text)
    return len(letters) >= 2


def _looks_like_gibberish(text):
    cleaned = text.strip().lower()
    if not cleaned or not _has_meaningful_letters(cleaned):
        return True
    alpha_only = re.sub(r"[^a-z]", "", cleaned)
    if len(alpha_only) >= 4 and len(set(alpha_only)) <= 2:
        return True
    if cleaned in {"asdf", "asdfgh", "qwerty", "zxcv", "test123"}:
        return True
    return False


def _validate_intake_input(step, raw_text):
    text = (raw_text or "").strip()
    lowered = text.lower()

    if not text:
        return False, "", (
            "It looks like your message was blank. Please type a brief response "
            "so I can continue your intake."
        )

    if step == "duration_severity" and DURATION_OR_SEVERITY_HINTS.search(text):
        return True, text, ""

    if _looks_like_gibberish(text):
        return False, "", (
            "I couldn't quite understand that input. Could you please reply "
            "using a clear word or short phrase?"
        )

    if step == "patient_name":
        if lowered in VAGUE_NON_ANSWERS or lowered in NONE_EQUIVALENTS:
            return False, "", (
                "Hello! To get started, please enter your full name "
                "(for example, 'Sarah Jenkins')."
            )
        if re.search(r"\d", text):
            return False, "", (
                "Please enter a valid name using letters only "
                "(for example, 'Sarah Jenkins')."
            )
        if len(text) < 2:
            return False, "", "Please provide your full name (at least 2 characters)."
        return True, text.title() if text.islower() else text, ""

    if step == "chief_complaint":
        if lowered in VAGUE_NON_ANSWERS or lowered in NONE_EQUIVALENTS or len(text) < 4:
            return False, "", (
                "Could you describe your main symptoms in a little more detail? "
                "For example: 'dry cough and mild fever' or 'headache and sore throat'."
            )
        return True, text, ""

    if step == "duration_severity":
        if lowered in VAGUE_NON_ANSWERS or lowered in NONE_EQUIVALENTS:
            return False, "", (
                "Please share roughly how long the symptoms have lasted and/or "
                "how severe they feel (for example: '3 days, moderate 5/10')."
            )
        if not DURATION_OR_SEVERITY_HINTS.search(text):
            return False, "", (
                "Please include a timeframe or severity level (such as 'since Tuesday', "
                "'for 3 days', 'mild', 'moderate', or '6/10')."
            )
        return True, text, ""

    if step == "associated_symptoms":
        if lowered in NONE_EQUIVALENTS:
            return True, "Denies additional associated symptoms", ""
        if lowered in VAGUE_NON_ANSWERS or len(text) < 3:
            return False, "", (
                "Please let me know any extra symptoms (like fever, dizziness, or "
                "shortness of breath), or reply 'none' if you don't have any."
            )
        return True, text, ""

    if step == "medical_history":
        if lowered in NONE_EQUIVALENTS:
            return True, "No known allergies, medications, or prior history reported", ""
        if lowered in VAGUE_NON_ANSWERS or len(text) < 3:
            return False, "", (
                "Please share any medical conditions, medications, or allergies, "
                "or type 'none' if none apply."
            )
        return True, text, ""

    return True, text, ""


def _build_intake_summary(state):
    data = state["intake_data"]
    completed_count = sum(1 for key in INTAKE_STEPS[:-1] if data.get(key))
    is_complete = state["intake_step"] == "completed"
    return {
        "patient_name": data["patient_name"] or "Pending",
        "chief_complaint": data["chief_complaint"] or "Pending",
        "duration_severity": data["duration_severity"] or "Pending",
        "associated_symptoms": data["associated_symptoms"] or "Pending",
        "medical_history": data["medical_history"] or "Pending",
        "completed_steps": completed_count,
        "total_steps": len(INTAKE_STEPS) - 1,
        "current_step": state["intake_step"],
        "is_complete": is_complete,
        "status": "Ready for Clinician Review" if is_complete else "In Progress",
        "record_id": state.get("intake_record_id"),
    }

def _save_intake_record(state):

    summary = _build_intake_summary(state)

    record = {
        "id": _next_intake_id[0],

        "patient_id": session["user_id"],

        "patient_name": (
            _get_auth_context()["patient_name"]
        ),

        "chief_complaint": summary["chief_complaint"],

        "duration_severity": summary["duration_severity"],

        "associated_symptoms": summary["associated_symptoms"],

        "medical_history": summary["medical_history"],

        "status": "Ready for Clinician Review",

        "created_at": datetime.now().isoformat(
            timespec="minutes"
        )
    }

    _next_intake_id[0] += 1

    _intake_records.append(record)

    state["intake_submitted"] = True

    state["intake_record_id"] = record["id"]

    return record


# ============================================================
# SCHEDULING, SLOTS & RECEPTIONIST LOGIC
# ============================================================

def _available_slots(clinician_filter=None, preloaded_appts=None, backend_hint=None):
    """Return upcoming clinic slots respecting operating hours & MySQL bookings."""
    if backend_hint == "mysql_unavailable":
        return []

    if preloaded_appts is None:
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return []
    else:
        all_appts = preloaded_appts

    now = datetime.now()
    clinicians = (
        [c["name"] for c in CLINIC_CLINICIANS if c["name"].lower() == clinician_filter.lower()]
        if clinician_filter
        else [c["name"] for c in CLINIC_CLINICIANS]
    )
    if not clinicians:
        clinicians = [c["name"] for c in CLINIC_CLINICIANS]

    booked = set()
    for a in all_appts:
        if a["status"] == "scheduled":
            dt_obj = _parse_any_datetime(a.get("datetime"))
            if dt_obj:
                booked.add((a["clinician"].lower(), _normalize_storage_datetime(dt_obj)))

    slots = []
    for offset in range(0, 8):
        day = (now + timedelta(days=offset)).date()
        weekday = day.weekday()
        if weekday == 6:  # Sunday closed
            continue
        times = [(9, 30), (11, 15), (13, 0)] if weekday == 5 else [(9, 30), (11, 15), (14, 0), (15, 30)]

        for clinician in clinicians:
            for hour, minute in times:
                slot_dt = datetime(day.year, day.month, day.day, hour, minute)
                if slot_dt <= now + timedelta(minutes=15):
                    continue
                storage_dt = _normalize_storage_datetime(slot_dt)
                if (clinician.lower(), storage_dt) not in booked:
                    label = slot_dt.strftime("%a %b %d at %I:%M %p").replace(" 0", " ")
                    slots.append({
                        "clinician": clinician,
                        "datetime": slot_dt.strftime("%Y-%m-%dT%H:%M"),
                        "label": f"{clinician} — {label}",
                    })
                if len(slots) >= 6:
                    return slots
    return slots


def _build_receipt(appt):
    dt = _parse_any_datetime(appt["datetime"])
    return {
        "confirmation_code": f"CAI-{8800 + appt['id']}",
        "appointment_id": appt["id"],
        "patient_name": appt["patient_name"],
        "clinician": appt["clinician"],
        "datetime": dt.strftime("%Y-%m-%dT%H:%M") if dt else str(appt["datetime"]),
        "formatted_datetime": _format_display_datetime(appt["datetime"]),
        "reason": appt["reason"],
        "status": appt["status"],
    }


def _create_appointment_record(patient_name, clinician, dt_str, reason="", patient_id=None):
    patient_name = (patient_name or "").strip()
    clinician = (clinician or "").strip()
    dt_str = (dt_str or "").strip()
    reason = (reason or "").strip()

    if not patient_name or not clinician or not dt_str:
        return None, "Patient name, clinician, and date/time are required.", 400

    matched_doc = _match_clinician(clinician)
    if not matched_doc:
        return (
            None,
            f"'{clinician}' is not a supported clinic physician. Please choose Dr. Chen, Dr. Patel, or Dr. Rivera.",
            400,
        )

    dt = _parse_any_datetime(dt_str)
    if not dt:
        return None, "Date and time must be ISO 8601 (YYYY-MM-DDTHH:MM).", 400

    hours_err = _validate_appointment_datetime(dt)
    if hours_err:
        return None, hours_err, 400

    appt, err, status_code, _backend = _insert_appointment(
        patient_name, matched_doc, dt, reason or "Booked via AI Receptionist", patient_id=patient_id
    )
    if err:
        return None, err, status_code

    return _build_receipt(appt), "", 201


def _match_clinician(text):
    lowered = (text or "").lower()
    for doc in CLINIC_CLINICIANS:
        surname = doc["name"].split()[-1].lower()
        if surname in lowered or doc["name"].lower() in lowered:
            return doc["name"]
    return ""


MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_MONTH_NAMES_RE = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)


def _extract_explicit_date(lowered):
    """Extract an explicit calendar date (e.g. 'December 7, 2026', '2026-12-07', '12/07/2026')."""
    # Month Day[, Year] e.g. 'december 7, 2026' or 'dec 7th'
    m1 = re.search(rf"\b({_MONTH_NAMES_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{{4}}))?\b", lowered)
    if m1:
        month = MONTH_MAP[m1.group(1)]
        day = int(m1.group(2))
        year = int(m1.group(3)) if m1.group(3) else datetime.now().year
        try:
            return datetime(year, month, day).date(), True
        except ValueError:
            return None, True

    # Day Month [Year] e.g. '7 december 2026'
    m2 = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAMES_RE})(?:\s*,?\s*(\d{{4}}))?\b", lowered)
    if m2:
        day = int(m2.group(1))
        month = MONTH_MAP[m2.group(2)]
        year = int(m2.group(3)) if m2.group(3) else datetime.now().year
        try:
            return datetime(year, month, day).date(), True
        except ValueError:
            return None, True

    # ISO date e.g. '2026-12-07'
    m3 = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", lowered)
    if m3:
        try:
            return datetime(int(m3.group(1)), int(m3.group(2)), int(m3.group(3))).date(), True
        except ValueError:
            return None, True

    # Slash date e.g. '12/07/2026' or '12/7'
    m4 = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b", lowered)
    if m4:
        month = int(m4.group(1))
        day = int(m4.group(2))
        year = int(m4.group(3)) if m4.group(3) else datetime.now().year
        try:
            return datetime(year, month, day).date(), True
        except ValueError:
            return None, True

    return None, False


def _parse_natural_datetime(text):
    """Parse ISO strings, explicit calendar dates, or relative date/time phrases."""
    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)\b", text)
    if iso_match:
        return iso_match.group(1).replace(" ", "T")[:16]

    lowered = text.lower()
    target_date = None

    explicit_date, saw_explicit = _extract_explicit_date(lowered)
    if saw_explicit:
        if explicit_date is None:
            return ""
        target_date = explicit_date
    elif "today" in lowered:
        target_date = datetime.now().date()
    elif "tomorrow" in lowered:
        target_date = (datetime.now() + timedelta(days=1)).date()
    else:
        day_names = [
            "monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday",
        ]
        for idx, day_name in enumerate(day_names):
            if day_name in lowered:
                today_idx = datetime.now().weekday()
                delta = (idx - today_idx) % 7 or 7
                target_date = (datetime.now() + timedelta(days=delta)).date()
                break

    if not target_date:
        return ""

    time_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lowered)
    if not time_match:
        time_match_24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lowered)
        if time_match_24:
            hour = int(time_match_24.group(1))
            minute = int(time_match_24.group(2))
            return datetime(target_date.year, target_date.month, target_date.day, hour, minute).strftime("%Y-%m-%dT%H:%M")
        return ""

    hour = int(time_match.group(1))
    minute = int(time_match.group(2) or 0)
    meridiem = time_match.group(3)
    if hour == 12:
        hour = 0 if meridiem == "am" else 12
    elif meridiem == "pm":
        hour += 12

    return datetime(target_date.year, target_date.month, target_date.day, hour, minute).strftime("%Y-%m-%dT%H:%M")


def _detect_unsupported_request(text):
    """Detect out-of-scope services, unknown clinicians/specialties, or unsupported admin/billing."""
    lowered = text.lower()

    if UNSUPPORTED_SERVICE_PATTERN.search(lowered):
        return (
            "Sorry, that service isn't supported through the AI Receptionist. "
            "I can only schedule standard in-clinic outpatient consultations with "
            "Dr. Chen (General Physician), Dr. Patel (Cardiology), or Dr. Rivera (Neurology) — "
            "not imaging (MRI/X-ray/CT/ultrasound), lab draws, surgeries, dental/vision exams, "
            "walk-ins, home visits, or telehealth calls."
        )

    for surname in DR_MENTION_PATTERN.findall(lowered):
        if surname not in KNOWN_CLINICIAN_SURNAMES and surname not in IGNORED_DR_TOKENS:
            return (
                f"Dr. {surname.title()} is not on our clinic roster. "
                "Our supported clinicians are Dr. Chen (General Physician), "
                "Dr. Patel (Cardiology), and Dr. Rivera (Neurology). "
                "Would you like to check openings with one of them?"
            )

    spec_match = UNSUPPORTED_SPECIALTY_PATTERN.search(lowered)
    if spec_match:
        return (
            f"We don't currently offer {spec_match.group(1)} appointments here. "
            "Our supported clinic clinicians are Dr. Chen (General Physician), "
            "Dr. Patel (Cardiology), and Dr. Rivera (Neurology)."
        )

    if UNSUPPORTED_BILLING_OR_RECORDS_PATTERN.search(lowered):
        return (
            "That request isn't supported by the AI Receptionist. Billing, payments, "
            "insurance claims, clinical SOAP/record exports, account password changes, "
            "and automated SMS/phone calls cannot be processed here. Please contact "
            "Front Desk staff or use your Clinician/Admin portal."
        )

    return ""


def _is_capabilities_query(text):
    lowered = text.lower()
    return any(phrase in lowered for phrase in (
        "what appointment features",
        "supported appointment",
        "supported features",
        "what features",
        "what can you do",
        "what do you support",
        "how can you help",
        "help menu",
        "what does the bot do",
    )) or lowered.strip() in {"help", "features", "capabilities"}


def _detect_appointment_howto(text):
    lowered = text.lower()
    is_howto = bool(re.search(r"\b(how\s+(do|can|to)|what\s+is\s+the\s+policy|can\s+i\s+(cancel|reschedule)\s+for\s+free|cancellation\s+policy|reschedul\w*\s+policy)\b", lowered))
    if not is_howto:
        return ""

    if "cancel" in lowered and "reschedule" in lowered:
        return (
            "You can reschedule or cancel your own appointment at least 24 hours "
            "in advance free of charge. Reply 'reschedule #<id> to <date/time>' "
            "(for example, 'reschedule #1 to tomorrow at 2:00 PM') or 'cancel #<id>' "
            "and it updates in the Front Desk queue right away."
        )
    if "cancel" in lowered:
        return (
            "To cancel your appointment, reply with 'cancel #<id>' (for example, 'cancel #1'). "
            "Cancellations made at least 24 hours in advance are free of charge and "
            "immediately sync with the Front Desk queue."
        )
    if "reschedule" in lowered:
        return (
            "To reschedule your appointment, reply with 'reschedule #<id> to <new date/time>' "
            "(for example, 'reschedule #1 to tomorrow at 2:00 PM'). Rescheduling is "
            "supported during clinic hours (Mon–Fri 8 AM–6 PM, Sat 9 AM–2 PM) when the "
            "clinician has no conflict."
        )
    if "book" in lowered or "schedule" in lowered:
        return (
            "To book an appointment, click 'Book an appointment' in chat or use the "
            "Appointment & Receipt form on the right. Choose Dr. Chen, Dr. Patel, or "
            "Dr. Rivera during clinic hours (Mon–Fri 8 AM–6 PM, Sat 9 AM–2 PM) and you'll "
            "get a confirmation code (e.g. CAI-8801) synced with the Front Desk queue."
        )
    return ""


def _detect_faq(text):
    lowered = text.lower()
    if any(k in lowered for k in ("hour", "open", "close", "closing", "schedule hours")):
        return CLINIC_FAQS["hours"]
    if any(k in lowered for k in ("where", "location", "address", "parking", "directions")):
        return CLINIC_FAQS["location"]
    if any(k in lowered for k in ("doctor", "clinician", "specialist", "physician", "who works")):
        return CLINIC_FAQS["doctors"]
    if any(k in lowered for k in ("policy", "policies", "bring", "insurance", "health card")):
        return CLINIC_FAQS["policy"]
    if any(k in lowered for k in ("privacy", "hipaa", "phi", "data", "security")):
        return CLINIC_FAQS["privacy"]
    return ""


def _is_front_desk_queue_query(text):
    lowered = text.lower()
    return any(phrase in lowered for phrase in (
        "today's queue",
        "todays queue",
        "front desk queue",
        "frontdesk queue",
        "clinic queue",
        "show queue",
        "view queue",
        "appointment queue",
    ))


def _is_appointment_lookup(text):
    lowered = text.lower()
    if _is_front_desk_queue_query(lowered):
        return True
    if any(action in lowered for action in ("book", "schedule", "cancel", "reschedule")):
        if not any(q in lowered for q in ("check", "view", "list", "show", "my appointments", "queue", "status", "do i have")):
            return False
    return any(k in lowered for k in (
        "my appointment", "check appointment", "view appointment",
        "list appointment", "show appointment", "scheduled appointment",
        "appointment status", "do i have an appointment", "check #",
        "appointments for ",
    ))


def _quick_replies_for_state(state):
    if state["mode"] == "intake":
        step = state["intake_step"]
        if step == "patient_name":
            return ["Sarah Jenkins", "Alex Morgan", "John Doe"]
        if step == "chief_complaint":
            return [
                "Dry cough and mild fever",
                "Sore throat and fatigue",
                "Persistent headache",
            ]
        if step == "duration_severity":
            return [
                "Since Tuesday, mild (4/10)",
                "For 3 days, moderate (6/10)",
                "Started yesterday morning, mild",
            ]
        if step == "associated_symptoms":
            return [
                "Mild chills, no chest pain",
                "Fatigue and nasal congestion",
                "None",
            ]
        if step == "medical_history":
            return [
                "Mild asthma, no known drug allergies",
                "Penicillin allergy, no daily meds",
                "None",
            ]
        return ["Switch to AI Receptionist", "Start new intake"]

    draft = state["booking_draft"]
    if draft["active"]:
        if draft["step"] == "clinician":
            return ["Dr. Chen", "Dr. Patel", "Dr. Rivera"]
        if draft["step"] == "datetime":
            slots = _available_slots(draft.get("clinician"))
            return [s["label"] for s in slots[:3]]
        if draft["step"] == "reason":
            return ["Follow-up consultation", "New symptom check-up", "Routine physical"]

    return [
        "What appointment features do you support?",
        "Show available appointment slots",
        "Check my appointments",
        "Book an appointment",
        "What are your clinic hours?",
    ]


def _handle_intake_message(state, text):
    step = state["intake_step"]
    lowered = text.strip().lower()
    if step == "completed":
        if "receptionist" in lowered:
            state["mode"] = "receptionist"
            return (
                "Switched to AI Receptionist mode. Ask about supported appointment features, "
                "clinic hours, location, or say 'Book an appointment'.",
                True,
                "Receptionist Ready",
                True,
                False,
            )
        if "new intake" in lowered or "reset" in lowered:
            fresh = _new_session_state()
            fresh["messages"] = []
            state.clear()
            state.update(fresh)
            return INTAKE_PROMPTS["patient_name"], True, "Guided Intake", True, False
        return (
            "Your pre-visit intake summary is already complete and ready for "
            "your clinician. Click 'New Conversation' to reset or switch to "
            "'AI Receptionist & Booking' to manage appointments.",
            True,
            "Completed",
            True,
            False,
        )

    valid, cleaned_value, error_msg = _validate_intake_input(step, text)
    if not valid:
        return error_msg, False, "Validation Prompt", True, False

    state["intake_data"][step] = cleaned_value
    if step == "patient_name" and not state.get("bound_patient_name"):
        state["bound_patient_name"] = cleaned_value

    next_index = INTAKE_STEPS.index(step) + 1
    next_step = INTAKE_STEPS[next_index]
    state["intake_step"] = next_step

    if next_step == "completed":
        record = _save_intake_record(state)
        reply = (
            f"Thank you, {record['patient_name']}! Your pre-visit intake is complete "
            f"(Intake #{record['id']}). I've prepared a structured summary on the right "
            f"panel for your clinician to review. You can also switch to AI Receptionist "
            f"if you need to book or manage an appointment."
        )
        return reply, True, "Intake Complete", True, False

    prompt = INTAKE_PROMPTS[next_step].format(**state["intake_data"])
    return prompt, True, "Guided Intake", True, False


def _handle_receptionist_booking_flow(state, text, auth):
    draft = state["booking_draft"]
    lowered = text.lower()

    if any(word in lowered for word in ("stop", "nevermind", "abort", "exit booking", "cancel booking")):
        draft.update({
            "active": False,
            "step": None,
            "patient_name": "",
            "clinician": "",
            "datetime": "",
            "reason": "",
        })
        return "No problem — I've exited the booking flow. How else can I help?", True, "Receptionist", True, False

    if draft["step"] == "patient_name":
        if _looks_like_gibberish(text) or lowered in VAGUE_NON_ANSWERS or re.search(r"\d", text):
            return "Please enter the patient's full name (e.g., 'Sarah Jenkins').", False, "Validation Prompt", True, False
        candidate_name = text.title() if text.islower() else text.strip()
        allowed, resolved_name, auth_err = _check_booking_identity(candidate_name, state, auth)
        if not allowed:
            return auth_err, False, "Access Denied", False, True
        draft["patient_name"] = resolved_name
        if not draft["clinician"]:
            draft["step"] = "clinician"
            return (
                f"Got it, {draft['patient_name']}. Which clinician would you like to see: "
                "Dr. Chen, Dr. Patel, or Dr. Rivera?",
                True,
                "Booking",
                True,
                False,
            )
        draft["step"] = "datetime"
        slots = _available_slots(draft["clinician"])
        if not slots:
            draft.update({"active": False, "step": None, "patient_name": "", "clinician": "", "datetime": "", "reason": ""})
            return _db_unavailable_msg(), False, "Database Unavailable", True, False
        slot_preview = ", ".join(s["label"].split(" — ")[1] for s in slots[:3])
        return (
            f"Which date and time works best with {draft['clinician']}? "
            f"Next open times: {slot_preview}.",
            True,
            "Booking",
            True,
            False,
        )

    if draft["step"] == "clinician":
        unsupported_msg = _detect_unsupported_request(text)
        if unsupported_msg:
            return unsupported_msg, False, "Unsupported Request", False, False
        clinician = _match_clinician(text)
        if not clinician:
            return (
                "That clinician is not available. Please choose one of our supported "
                "clinic doctors: Dr. Chen, Dr. Patel, or Dr. Rivera.",
                False,
                "Unsupported Request",
                False,
                False,
            )
        draft["clinician"] = clinician
        draft["step"] = "datetime"
        slots = _available_slots(clinician)
        if not slots:
            draft.update({"active": False, "step": None, "patient_name": "", "clinician": "", "datetime": "", "reason": ""})
            return _db_unavailable_msg(), False, "Database Unavailable", True, False
        slot_preview = ", ".join(s["label"].split(" — ")[1] for s in slots[:3])
        return (
            f"Great, {clinician}. What date and time would you like? "
            f"Available options include: {slot_preview}.",
            True,
            "Booking",
            True,
            False,
        )

    if draft["step"] == "datetime":
        matched_slot = next((s for s in _available_slots() if s["label"].lower() == lowered), None)
        dt_iso = matched_slot["datetime"] if matched_slot else _parse_natural_datetime(text)
        if not dt_iso:
            return (
                "Please provide a valid date and time (for example, 'tomorrow at 10:00 AM' "
                "or pick one of the suggested slot buttons below).",
                False,
                "Validation Prompt",
                True,
                False,
            )
        parsed_dt = _parse_any_datetime(dt_iso)
        hours_err = _validate_appointment_datetime(parsed_dt)
        if hours_err:
            return hours_err, False, "Unsupported Request", False, False
        draft["datetime"] = dt_iso
        draft["step"] = "reason"
        return "What is the brief reason for the visit? (Or say 'routine checkup'.)", True, "Booking", True, False

    if draft["step"] == "reason":
        reason = "Routine check-up" if lowered in NONE_EQUIVALENTS else text.strip()
        if _looks_like_gibberish(reason):
            return "Please provide a brief visit reason (or say 'none').", False, "Validation Prompt", True, False
        draft["reason"] = reason
        receipt, err, status_code = _create_appointment_record(
            draft["patient_name"], draft["clinician"], draft["datetime"], draft["reason"],
            patient_id=auth["user_id"] if auth["is_authenticated_patient"] else None,
        )
        draft.update({
            "active": False,
            "step": None,
            "patient_name": "",
            "clinician": "",
            "datetime": "",
            "reason": "",
        })
        if err:
            tag = "Database Unavailable" if status_code == 503 else "Scheduling Conflict"
            return f"Unable to finalize booking: {err}", False, tag, True, False
        if receipt["appointment_id"] not in state["owned_appointment_ids"]:
            state["owned_appointment_ids"].append(receipt["appointment_id"])
        if not auth["is_staff"] and not state.get("bound_patient_name"):
            state["bound_patient_name"] = receipt["patient_name"]
        state["last_receipt"] = receipt
        return (
            f"Booking confirmed! Confirmation #{receipt['confirmation_code']} for "
            f"{receipt['patient_name']} with {receipt['clinician']} on "
            f"{receipt['formatted_datetime']}. It is saved in MySQL and synced with the Front Desk queue.",
            True,
            "Booking Confirmed",
            True,
            False,
        )

    return "Let's try that again. How can I assist you?", False, "Receptionist", True, False


def _handle_receptionist_message(state, text, auth):
    """Process Receptionist Bot queries and return (reply, valid, tag, supported, access_denied)."""
    cleaned = (text or "").strip()
    lowered = cleaned.lower()

    if not cleaned:
        return (
            "Please enter a question or scheduling request (for example: "
            "'What appointment features do you support?' or 'Book an appointment').",
            False,
            "Validation Prompt",
            True,
            False,
        )

    # Continue active booking conversation if already started
    if state["booking_draft"]["active"]:
        return _handle_receptionist_booking_flow(state, cleaned, auth)

    if _looks_like_gibberish(cleaned):
        return (
            "I didn't understand that message. You can ask about supported appointment "
            "features, clinic hours, location, doctors, or book/reschedule/cancel your appointment.",
            False,
            "Validation Prompt",
            True,
            False,
        )

    # Explicit unsupported requests (services, unknown doctors/specialties, billing/records)
    unsupported_msg = _detect_unsupported_request(cleaned)
    if unsupported_msg:
        return unsupported_msg, False, "Unsupported Request", False, False

    # Capabilities / supported appointment features overview
    if _is_capabilities_query(cleaned):
        return SUPPORTED_FEATURES_SUMMARY, True, "Supported Features", True, False

    # Informational how-to questions about booking/rescheduling/cancelling (do NOT mutate DB)
    howto_answer = _detect_appointment_howto(cleaned)
    if howto_answer:
        return howto_answer, True, "Appointment Guide", True, False

    # Routine clinic FAQs
    faq_answer = _detect_faq(cleaned)
    if faq_answer:
        return faq_answer, True, "Clinic FAQ", True, False

    # Staff-only Front Desk queue restriction (check BEFORE general lookup/DB error)
    if _is_front_desk_queue_query(cleaned):
        if not auth["is_staff"]:
            return (
                "Access Restricted: Viewing the clinic-wide Front Desk queue is "
                "restricted to authorized clinic staff.",
                False,
                "Access Restricted",
                False,
                True,
            )
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return _db_unavailable_msg(), False, "Database Unavailable", True, False
        today_str = datetime.now().date().isoformat()
        todays = [
            a for a in all_appts
            if a["status"] == "scheduled" and str(a["datetime"]).startswith(today_str)
        ]
        if not todays:
            return "There are currently no appointments scheduled in today's Front Desk queue.", True, "Front Desk Queue", True, False
        lines = ", ".join(
            f"#{a['id']} {a['patient_name']} with {a['clinician']} ({_format_display_datetime(a['datetime'])})"
            for a in todays
        )
        return f"Today's scheduled Front Desk queue ({len(todays)}): {lines}.", True, "Front Desk Queue", True, False

    # Appointment lookup (strictly scoped to caller's authorized appointments)
    if _is_appointment_lookup(cleaned):
        if auth["role"] == "anonymous":
            return (
                "Access Denied: Please log in to view, reschedule, or cancel appointments.",
                False,
                "Access Denied",
                False,
                True,
            )
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return _db_unavailable_msg(), False, "Database Unavailable", True, False

        id_match = re.search(r"(?:#|\bappointment\s+|\bid\s+)(\d+)\b", cleaned, re.IGNORECASE)
        if id_match:
            appt_id = int(id_match.group(1))
            match = next((a for a in all_appts if a["id"] == appt_id), None)
            if not match:
                return f"I couldn't find appointment #{appt_id}.", False, "Appointment Lookup", True, False
            if not _can_access_appointment(match, state, auth):
                return (
                    "Access Denied: You do not have permission to view another patient's appointment.",
                    False,
                    "Access Denied",
                    False,
                    True,
                )
            return (
                f"Appointment #{match['id']} (CAI-{8800 + match['id']}): "
                f"{match['patient_name']} with {match['clinician']} on "
                f"{_format_display_datetime(match['datetime'])} — Status: {match['status']}.",
                True,
                "Appointment Lookup",
                True,
                False,
            )

        if _mentions_other_patient(cleaned, all_appts, state, auth):
            return (
                "Access Denied: You can only view your own appointments.",
                False,
                "Access Denied",
                False,
                True,
            )

        # If authenticated patient asks for a different name via "appointments for <X>"
        for_name = re.search(r"\bappointments?\s+for\s+([a-z]+(?:\s+[a-z]+)?)\b", lowered)
        if for_name and not auth["is_staff"]:
            asked_name = for_name.group(1).strip()
            allowed_name = auth["patient_name"] if auth["is_authenticated_patient"] else state.get("bound_patient_name", "")
            if not allowed_name or asked_name.lower() != allowed_name.lower():
                return (
                    "Access Denied: You can only view your own appointments.",
                    False,
                    "Access Denied",
                    False,
                    True,
                )

        visible = _visible_appointments_for_caller(all_appts, state, auth)
        if not visible:
            return (
                "You currently have no scheduled appointments on your account. "
                "Say 'Book an appointment' to schedule one.",
                True,
                "Appointment Lookup",
                True,
                False,
            )

        summary = "; ".join(
            f"#{a['id']} {a['patient_name']} with {a['clinician']} on {_format_display_datetime(a['datetime'])} [{a['status']}]"
            for a in visible[:5]
        )
        return f"Your appointments ({len(visible)}): {summary}.", True, "Appointment Lookup", True, False

    # Available slots query
    if any(k in lowered for k in ("slot", "opening", "openings", "available", "availability")):
        clinician = _match_clinician(cleaned)
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return _db_unavailable_msg(), False, "Database Unavailable", True, False
        slots = _available_slots(clinician or None, preloaded_appts=all_appts, backend_hint=backend)
        if not slots:
            return "There are currently no open slots available.", True, "Scheduling", True, False
        summary_lines = ", ".join(s["label"] for s in slots[:4])
        return (
            f"Here are the next available openings: {summary_lines}. "
            f"Say 'Book an appointment' or select a slot below to schedule.",
            True,
            "Available Slots",
            True,
            False,
        )

    # Cancel appointment action (enforces authentication & ownership)
    if "cancel" in lowered:
        if auth["role"] == "anonymous":
            return (
                "Access Denied: Please log in to cancel an appointment.",
                False,
                "Access Denied",
                False,
                True,
            )
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return _db_unavailable_msg(), False, "Database Unavailable", True, False

        id_match = re.search(r"(?:#|\bappointment\s+|\bid\s+)(\d+)\b", cleaned, re.IGNORECASE)
        if id_match:
            appt_id = int(id_match.group(1))
            target = next((a for a in all_appts if a["id"] == appt_id), None)
            if not target:
                return f"Appointment #{appt_id} was not found.", False, "Validation Prompt", True, False
            if not _can_access_appointment(target, state, auth):
                return (
                    "Access Denied: You can only cancel your own appointments.",
                    False,
                    "Access Denied",
                    False,
                    True,
                )
            updated, err, status_code, _b = _cancel_appointment_record(appt_id)
            if err:
                tag = "Database Unavailable" if status_code == 503 else "Validation Prompt"
                return err, False, tag, True, False
            if state.get("last_receipt") and state["last_receipt"]["appointment_id"] == updated["id"]:
                state["last_receipt"]["status"] = "cancelled"
            return (
                f"Appointment #{updated['id']} for {updated['patient_name']} with "
                f"{updated['clinician']} has been cancelled and updated in MySQL / the Front Desk queue.",
                True,
                "Cancelled",
                True,
                False,
            )

        if _mentions_other_patient(cleaned, all_appts, state, auth):
            return (
                "Access Denied: You can only cancel your own appointments.",
                False,
                "Access Denied",
                False,
                True,
            )

        visible_scheduled = [
            a for a in _visible_appointments_for_caller(all_appts, state, auth)
            if a["status"] == "scheduled"
        ]
        if not visible_scheduled:
            return "You have no active scheduled appointments to cancel.", True, "Receptionist", True, False

        target = next((a for a in visible_scheduled if a["patient_name"].lower() in lowered), None)
        if not target and len(visible_scheduled) == 1:
            target = visible_scheduled[0]

        if not target:
            appt_list = "; ".join(
                f"#{a['id']} {a['patient_name']} ({a['clinician']} at {_format_display_datetime(a['datetime'])})"
                for a in visible_scheduled
            )
            return (
                f"Which of your appointments would you like to cancel? Active bookings: {appt_list}. "
                f"Reply with 'cancel #<id>' (for example, 'cancel #{visible_scheduled[0]['id']}').",
                True,
                "Cancel Appointment",
                True,
                False,
            )

        updated, err, status_code, _b = _cancel_appointment_record(target["id"])
        if err:
            tag = "Database Unavailable" if status_code == 503 else "Validation Prompt"
            return err, False, tag, True, False
        if state.get("last_receipt") and state["last_receipt"]["appointment_id"] == updated["id"]:
            state["last_receipt"]["status"] = "cancelled"
        return (
            f"Appointment #{updated['id']} for {updated['patient_name']} with "
            f"{updated['clinician']} has been cancelled and updated in MySQL / the Front Desk queue.",
            True,
            "Cancelled",
            True,
            False,
        )

    # Reschedule appointment action (enforces authentication & ownership)
    if "reschedule" in lowered:
        if auth["role"] == "anonymous":
            return (
                "Access Denied: Please log in to reschedule an appointment.",
                False,
                "Access Denied",
                False,
                True,
            )
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return _db_unavailable_msg(), False, "Database Unavailable", True, False

        target = None
        id_match = re.search(r"(?:#|\bappointment\s+|\bid\s+)(\d+)\b", cleaned, re.IGNORECASE)
        if id_match:
            appt_id = int(id_match.group(1))
            target = next((a for a in all_appts if a["id"] == appt_id), None)
            if not target:
                return f"Appointment #{appt_id} was not found.", False, "Validation Prompt", True, False
            if not _can_access_appointment(target, state, auth):
                return (
                    "Access Denied: You can only reschedule your own appointments.",
                    False,
                    "Access Denied",
                    False,
                    True,
                )
            if target["status"] == "cancelled":
                return "Cannot reschedule a cancelled appointment.", False, "Validation Prompt", True, False

        if _mentions_other_patient(cleaned, all_appts, state, auth):
            return (
                "Access Denied: You can only reschedule your own appointments.",
                False,
                "Access Denied",
                False,
                True,
            )

        visible_scheduled = [
            a for a in _visible_appointments_for_caller(all_appts, state, auth)
            if a["status"] == "scheduled"
        ]
        if not target:
            if not visible_scheduled:
                return "You have no active scheduled appointments to reschedule.", True, "Receptionist", True, False
            target = next((a for a in visible_scheduled if a["patient_name"].lower() in lowered), None)
            if not target and len(visible_scheduled) == 1:
                target = visible_scheduled[0]

        new_dt_str = _parse_natural_datetime(cleaned)
        if not target:
            appt_list = "; ".join(
                f"#{a['id']} {a['patient_name']} ({a['clinician']})"
                for a in visible_scheduled
            )
            return (
                f"Please specify which appointment ID to reschedule and the new date/time. "
                f"Your active bookings: {appt_list}.",
                True,
                "Reschedule",
                True,
                False,
            )
        if not new_dt_str:
            return (
                f"What new date and time would you like for appointment #{target['id']} "
                f"({target['patient_name']} with {target['clinician']})? "
                f"Example: 'reschedule #{target['id']} to tomorrow at 2:00 PM'.",
                False,
                "Reschedule",
                True,
                False,
            )

        new_dt = _parse_any_datetime(new_dt_str)
        hours_err = _validate_appointment_datetime(new_dt)
        if hours_err:
            return hours_err, False, "Unsupported Request", False, False

        updated, err, status_code, _b = _update_appointment_datetime(target["id"], new_dt)
        if err:
            tag = "Database Unavailable" if status_code == 503 else "Scheduling Conflict"
            return err, False, tag, True, False

        formatted = _format_display_datetime(updated["datetime"])
        if state.get("last_receipt") and state["last_receipt"]["appointment_id"] == updated["id"]:
            state["last_receipt"] = _build_receipt(updated)
        return (
            f"Appointment #{updated['id']} for {updated['patient_name']} with "
            f"{updated['clinician']} has been rescheduled to {formatted}.",
            True,
            "Rescheduled",
            True,
            False,
        )

    # Book appointment action (enforces patient identity isolation & MySQL availability)
    if any(k in lowered for k in ("book", "schedule", "appointment", "visit", "see dr")):
        all_appts, backend = _fetch_appointments()
        if all_appts is None or backend == "mysql_unavailable":
            return _db_unavailable_msg(), False, "Database Unavailable", True, False

        if auth["is_authenticated_patient"]:
            known_name = auth["patient_name"]
            for_match = re.search(r"\bfor\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b", cleaned)
            if for_match and for_match.group(1).strip().lower() != known_name.lower():
                return (
                    f"Access Denied: You can only book appointments for your own account ({known_name}).",
                    False,
                    "Access Denied",
                    False,
                    True,
                )
            if _mentions_other_patient(cleaned, all_appts, state, auth):
                return (
                    f"Access Denied: You can only book appointments for your own account ({known_name}).",
                    False,
                    "Access Denied",
                    False,
                    True,
                )
        else:
            known_name = state["intake_data"].get("patient_name") or state.get("bound_patient_name", "")

        clinician = _match_clinician(cleaned)
        dt_iso = _parse_natural_datetime(cleaned)

        if dt_iso:
            parsed_dt = _parse_any_datetime(dt_iso)
            hours_err = _validate_appointment_datetime(parsed_dt)
            if hours_err:
                return hours_err, False, "Unsupported Request", False, False

        if known_name and clinician and dt_iso:
            receipt, err, status_code = _create_appointment_record(
                known_name, clinician, dt_iso,
                state["intake_data"].get("chief_complaint") or "Consultation",
                patient_id=auth["user_id"] if auth["is_authenticated_patient"] else None,
            )
            if err:
                tag = "Database Unavailable" if status_code == 503 else "Scheduling Conflict"
                return err, False, tag, True, False
            if receipt["appointment_id"] not in state["owned_appointment_ids"]:
                state["owned_appointment_ids"].append(receipt["appointment_id"])
            if not auth["is_staff"] and not state.get("bound_patient_name"):
                state["bound_patient_name"] = receipt["patient_name"]
            state["last_receipt"] = receipt
            return (
                f"Booking confirmed! Confirmation #{receipt['confirmation_code']} for "
                f"{receipt['patient_name']} with {receipt['clinician']} on "
                f"{receipt['formatted_datetime']}.",
                True,
                "Booking Confirmed",
                True,
                False,
            )

        draft = state["booking_draft"]
        draft["active"] = True
        draft["patient_name"] = known_name
        draft["clinician"] = clinician
        draft["datetime"] = dt_iso
        draft["reason"] = ""

        if not draft["patient_name"]:
            draft["step"] = "patient_name"
            return "I'd be happy to book an appointment! What is the patient's full name?", True, "Booking", True, False
        if not draft["clinician"]:
            draft["step"] = "clinician"
            return (
                f"Sure, {draft['patient_name']}. Which clinician would you like to book with: "
                "Dr. Chen, Dr. Patel, or Dr. Rivera?",
                True,
                "Booking",
                True,
                False,
            )
        if not draft["datetime"]:
            draft["step"] = "datetime"
            slots = _available_slots(draft["clinician"], preloaded_appts=all_appts, backend_hint=backend)
            slot_preview = ", ".join(s["label"].split(" — ")[1] for s in slots[:3])
            return (
                f"Which date and time works best with {draft['clinician']}? "
                f"Next open times: {slot_preview}.",
                True,
                "Booking",
                True,
                False,
            )
        draft["step"] = "reason"
        return "What is the brief reason for the visit?", True, "Booking", True, False

    # Any other unrecognized / off-topic query in receptionist mode
    return (
        "Sorry, I can't help with that request. I am limited to clinic FAQs "
        "(hours, location, doctors, policies) and managing your own in-clinic "
        "appointments (checking slots, viewing your bookings, booking, rescheduling, and "
        "cancelling). Ask 'What appointment features do you support?' for details.",
        False,
        "Unsupported Request",
        False,
        False,
    )


def _state_payload(sid, state, auth=None, extra=None):
    auth = auth or _get_auth_context()
    all_appts, backend = _fetch_appointments()
    visible_appts = _visible_appointments_for_caller(all_appts, state, auth)
    payload = {
        "session_id": sid,
        "mode": state["mode"],
        "intake_summary": _build_intake_summary(state),
        "messages": state["messages"],
        "quick_replies": _quick_replies_for_state(state),
        "available_slots": _available_slots(preloaded_appts=all_appts, backend_hint=backend),
        "clinicians": CLINIC_CLINICIANS,
        "appointments": visible_appts,
        "appointment_backend": backend,
        "auth": {
            "role": auth["role"],
            "is_staff": auth["is_staff"],
            "patient_name": auth["patient_name"],
        },
        "last_receipt": state["last_receipt"],
    }
    if extra:
        payload.update(extra)
    return payload


# ============================================================
# FLASK BLUEPRINT ROUTES
# ============================================================

@intake_bot_bp.route("/api/bot/state", methods=["GET"])
@role_required(ROLE_PATIENT)
def get_bot_state():
    sid = _get_session_id()
    state = _get_state(sid)
    return jsonify(_state_payload(sid, state))


@intake_bot_bp.route("/api/bot/mode", methods=["POST"])
@role_required(ROLE_PATIENT)
def switch_bot_mode():
    data = request.get_json(silent=True) or {}
    sid = _get_session_id(data)
    state = _get_state(sid)
    requested_mode = data.get("mode")
    if requested_mode not in ("intake", "receptionist"):
        return jsonify({"error": "mode must be 'intake' or 'receptionist'"}), 400

    if requested_mode != state["mode"]:
        state["mode"] = requested_mode
        if requested_mode == "receptionist":
            _append_message(
                state,
                "bot",
                "Switched to AI Receptionist mode. Ask about supported appointment features, "
                "clinic hours, location, doctors, or say 'Book an appointment'.",
                "receptionist",
                tag="Receptionist Ready",
            )
        else:
            step = state["intake_step"]
            resume_text = (
                "Switched back to Pre-Visit Intake mode. Your intake summary is complete."
                if step == "completed"
                else f"Switched back to Pre-Visit Intake mode. {INTAKE_PROMPTS[step].format(**state['intake_data'])}"
            )
            _append_message(state, "bot", resume_text, "intake", tag="Guided Intake")

    return jsonify(_state_payload(sid, state))


@intake_bot_bp.route("/api/bot/message", methods=["POST"])
@role_required(ROLE_PATIENT)
def post_bot_message():
    data = request.get_json(silent=True) or {}
    sid = _get_session_id(data)
    state = _get_state(sid)
    auth = _get_auth_context()

    requested_mode = data.get("mode")
    if requested_mode in ("intake", "receptionist") and requested_mode != state["mode"]:
        state["mode"] = requested_mode
        if requested_mode == "receptionist":
            _append_message(
                state,
                "bot",
                "Switched to AI Receptionist mode. Ask about supported appointment features, "
                "clinic hours, location, doctors, or say 'Book an appointment'.",
                "receptionist",
                tag="Receptionist Ready",
            )

    raw_text = data.get("message", "")
    trimmed = raw_text.strip() if isinstance(raw_text, str) else ""
    mode = state["mode"]

    if trimmed:
        _append_message(state, "patient", trimmed, mode)

    # Emergency safeguard before any normal flow
    if trimmed and _is_emergency_request(trimmed, mode=mode):
        emergency_msg = (
            "Emergency Notice: I cannot handle urgent or emergency medical care. "
            "If you or someone else is experiencing a medical emergency (such as severe "
            "chest pain, trouble breathing, or severe bleeding), please call 911 or go "
            "to the nearest emergency room immediately."
        )
        _append_message(state, "bot", emergency_msg, mode, tag="Emergency Notice")
        return jsonify(_state_payload(sid, state, auth=auth, extra={
            "reply": emergency_msg,
            "valid": False,
            "supported": False,
            "access_denied": False,
            "guardrail_triggered": True,
        }))

    # Strict medical safety guardrail in both modes
    if trimmed and _is_medical_advice_request(trimmed):
        guardrail_msg = (
            "Safety Notice: I cannot diagnose conditions, provide medical advice, "
            "interpret lab results, perform triage, or prescribe/refill medications. "
            "Your information is recorded strictly for review by an authorized clinician."
        )
        if mode == "intake" and state["intake_step"] != "completed":
            current_prompt = INTAKE_PROMPTS[state["intake_step"]].format(**state["intake_data"])
            guardrail_msg = f"{guardrail_msg}\n\nTo continue your intake: {current_prompt}"
        _append_message(state, "bot", guardrail_msg, mode, tag="Safety Guardrail")
        return jsonify(_state_payload(sid, state, auth=auth, extra={
            "reply": guardrail_msg,
            "valid": False,
            "supported": False,
            "access_denied": False,
            "guardrail_triggered": True,
        }))

    if mode == "intake":
        reply, is_valid, tag, is_supported, access_denied = _handle_intake_message(state, trimmed)
    else:
        reply, is_valid, tag, is_supported, access_denied = _handle_receptionist_message(state, trimmed, auth)

    _append_message(state, "bot", reply, state["mode"], tag=tag)

    return jsonify(_state_payload(sid, state, auth=auth, extra={
        "reply": reply,
        "valid": is_valid,
        "supported": is_supported,
        "access_denied": access_denied,
        "guardrail_triggered": False,
    }))


@intake_bot_bp.route("/api/bot/reset", methods=["POST"])
@role_required(ROLE_PATIENT)
def reset_bot():
    data = request.get_json(silent=True) or {}
    sid = _get_session_id(data)
    requested_mode = data.get("mode", "intake")
    state = _new_session_state()
    if requested_mode == "receptionist":
        state["mode"] = "receptionist"
        state["messages"] = [
            {
                "sender": "bot",
                "mode": "receptionist",
                "text": (
                    "Hello! I'm the Clinical AI Receptionist. Ask me about supported "
                    "appointment features, clinic hours, location, clinicians, or say "
                    "'Book an appointment' to schedule a visit."
                ),
                "timestamp": _now_label(),
                "tag": "AI Receptionist",
            }
        ]
    _sessions[sid] = state
    return jsonify(_state_payload(sid, state))


@intake_bot_bp.route("/api/bot/book", methods=["POST"])
@role_required(ROLE_PATIENT)
def quick_book_appointment():
    data = request.get_json(silent=True) or {}
    sid = _get_session_id(data)
    state = _get_state(sid)
    auth = _get_auth_context()

    requested_name = data.get("patient_name") or state["intake_data"].get("patient_name", "")
    allowed, resolved_name, auth_err = _check_booking_identity(requested_name, state, auth)
    if not allowed:
        return jsonify({"error": auth_err, "access_denied": True}), 403

    clinician = data.get("clinician", "")
    dt_str = data.get("datetime", "")
    reason = data.get("reason") or state["intake_data"].get("chief_complaint", "")

    receipt, err, status_code = _create_appointment_record(
        resolved_name, clinician, dt_str, reason,
        patient_id=auth["user_id"] if auth["is_authenticated_patient"] else None,
    )
    if err:
        return jsonify({
            "error": err,
            "appointment_backend": "mysql_unavailable" if status_code == 503 else "mysql",
        }), status_code

    if receipt["appointment_id"] not in state["owned_appointment_ids"]:
        state["owned_appointment_ids"].append(receipt["appointment_id"])
    if not auth["is_staff"] and not state.get("bound_patient_name"):
        state["bound_patient_name"] = receipt["patient_name"]
    state["last_receipt"] = receipt

    confirm_msg = (
        f"Appointment confirmed via Receptionist Bot! Confirmation #{receipt['confirmation_code']} "
        f"for {receipt['patient_name']} with {receipt['clinician']} on "
        f"{receipt['formatted_datetime']}."
    )
    _append_message(state, "bot", confirm_msg, state["mode"], tag="Booking Confirmed")

    all_appts, backend = _fetch_appointments()
    visible_appts = _visible_appointments_for_caller(all_appts, state, auth)
    return jsonify({
        "receipt": receipt,
        "messages": state["messages"],
        "available_slots": _available_slots(preloaded_appts=all_appts, backend_hint=backend),
        "appointments": visible_appts,
        "appointment_backend": backend,
    }), 201


@intake_bot_bp.route(
    "/api/bot/appointments/<int:appt_id>/assign-owner",
    methods=["POST"]
)
@role_required(ROLE_FRONTDESK)
def assign_appointment_owner_route(appt_id):

    auth = _get_auth_context()

    if not auth["is_staff"]:

        return jsonify({
            "error": "Access denied. Only authorized staff can assign ownership.",
            "access_denied": True
        }), 403

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "JSON object required"}), 400

    raw_pid = data.get("patient_id")

    try:

        patient_id = int(raw_pid)

        if patient_id <= 0:

            raise ValueError

    except (TypeError, ValueError):

        return jsonify({
            "error": "patient_id must be a positive integer."
        }), 400

    if patient_intake_store.find_patient_by_id(patient_id) is None:

        return jsonify({
            "error": "Patient profile not found."
        }), 404

    ok, err, status_code = _assign_appointment_owner(
        appt_id,
        patient_id
    )

    if not ok:

        return jsonify({
            "error": err
        }), status_code

    return jsonify({
        "success": True,
        "appointment_id": appt_id,
        "patient_id": patient_id
    }), 200


@intake_bot_bp.route("/api/bot/intakes", methods=["GET"])
@role_required(ROLE_PATIENT, ROLE_CLINICIAN)
def list_intake_records():

    records = [
        record for record in _intake_records

        if can_access_current_patient(
            record.get("patient_id")
        )
    ]

    return jsonify(records)