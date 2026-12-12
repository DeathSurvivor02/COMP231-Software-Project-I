
# ============================================================
# CLINICAL AI SUITE - AUTHENTICATION AND RBAC
# COMP231 - Software Development Project I
# Module Owner: Sienna
# ============================================================

from functools import wraps
from flask import session, redirect, url_for, jsonify, request, render_template
from werkzeug.security import generate_password_hash, check_password_hash


# ============================================================
# USER ROLES
# ============================================================

ROLE_ADMIN = "admin"
ROLE_CLINICIAN = "clinician"
ROLE_PATIENT = "patient"
ROLE_FRONTDESK = "frontdesk"

VALID_ROLES = {
    ROLE_ADMIN,
    ROLE_CLINICIAN,
    ROLE_PATIENT,
    ROLE_FRONTDESK
}


# ============================================================
# AUTHENTICATION AND SESSION MANAGEMENT
# ============================================================

def login_user(user):
    """Store authenticated user information in the session."""

    if user["role"] not in VALID_ROLES:
        raise ValueError("Invalid user role.")

    session.clear()

    session["user_id"] = user["id"]
    session["role"] = user["role"]

    session["assigned_patient_ids"] = user.get(
        "assigned_patient_ids", []
    )

    session["username"] = user.get(
        "username", str(user["id"])
    )


def logout_user():
    """Remove the current user's session information."""

    session.clear()


def get_current_user():
    """Retrieve the authenticated user's authorization context."""

    if (
        session.get("user_id") is None
        or session.get("role") not in VALID_ROLES
    ):
        return None

    return {
        "id": session["user_id"],
        "role": session["role"],
        "assigned_patient_ids": session.get(
            "assigned_patient_ids", []
        )
    }


# ============================================================
# ROLE-BASED ACCESS CONTROL
# ============================================================

def role_required(*allowed_roles):
    """Restrict access to users with permitted roles."""

    def decorator(function):

        @wraps(function)
        def wrapper(*args, **kwargs):

            user = get_current_user()

            if user is None:

                if request.path.startswith("/api/"):
                    return jsonify({
                        "error": "Authentication required"
                    }), 401

                return redirect(url_for("login"))

            if user["role"] not in allowed_roles:

                if request.path.startswith("/api/") or request.is_json or (
                    request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html
                ):
                    return jsonify({
                        "error": "Access denied",
                        "message": "You do not have permission."
                    }), 403

                portal_map = {
                    ROLE_ADMIN: "admin_dashboard",
                    ROLE_CLINICIAN: "clinician_dashboard",
                    ROLE_PATIENT: "patient_dashboard",
                    ROLE_FRONTDESK: "frontdesk_dashboard",
                }
                endpoint = portal_map.get(user["role"], "home")
                return render_template(
                    "access_denied.html",
                    current_role=user["role"].title(),
                    home_portal_url=url_for(endpoint),
                ), 403

            return function(*args, **kwargs)

        return wrapper

    return decorator


def login_required(function):
    """Allow access only to authenticated users."""

    return role_required(*VALID_ROLES)(function)


# ============================================================
# PASSWORD SECURITY
# ============================================================

def hash_password(password):
    """Generate a secure hash for a password."""

    return generate_password_hash(password)


def verify_password(stored_hash, entered_password):
    """Verify a password against its stored hash."""

    return check_password_hash(
        stored_hash,
        entered_password
    )


# ============================================================
# PATIENT RECORD ACCESS CONTROL
# ============================================================

def can_access_patient_record(user, patient_id):
    """
    Patients: Their own records only.
    Clinicians: Records explicitly assigned to them.
    Administrators: No automatic clinical record access.
    Front Desk: No automatic clinical record access.
    """

    if (
        not user
        or patient_id is None
        or user.get("id") is None
    ):
        return False

    role = user.get("role")

    if role not in VALID_ROLES:
        return False

    if role == ROLE_PATIENT:
        return str(user["id"]) == str(patient_id)

    if role == ROLE_CLINICIAN:

        assigned_patients = user.get(
            "assigned_patient_ids", []
        )

        return str(patient_id) in {
            str(assigned_id)
            for assigned_id in assigned_patients
        }

    return False


# ============================================================
# ITERATION 2 - SESSION-BASED PATIENT ISOLATION
# ============================================================

def can_access_current_patient(patient_id):
    """Check whether the current user can access a patient."""

    return can_access_patient_record(
        get_current_user(),
        patient_id
    )


def filter_patient_records(records):
    """Return only records the current user may access."""

    return [
        record for record in records
        if can_access_current_patient(
            record.get("patient_id")
        )
    ]
