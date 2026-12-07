
# ============================================================
# CLINICAL AI SUITE
# COMP231 - Software Development Project I
# Centennial College - Group 1
# ============================================================
#
# PROJECT TEAM
#
# Haris Maleji - Agile Customer
# Ean - Clinical Documentation Developer
# Sienna - Security and Administration Developer
# Joel - Patient Experience Developer
# Tanzeef - Conversational Intake Developer
# Nick - Front Desk Developer
#
# ============================================================

import os

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session
)

from appointments import appointments_bp
from clinical_docs import clinical_docs_bp
from intake_bot import intake_bot_bp
from intake_bot import _fetch_appointments

from patient_intake import (
    patient_intake_bp,
    get_statistics,
    _intakes
)

# SIENNA - Authentication and Role-Based Access Control

from auth import (
    login_user,
    logout_user,
    role_required,
    hash_password,
    verify_password,
    filter_patient_records,
    ROLE_ADMIN,
    ROLE_CLINICIAN,
    ROLE_PATIENT,
    ROLE_FRONTDESK
)


# ============================================================
# APPLICATION CONFIGURATION
# ============================================================

app = Flask(__name__)

app.secret_key = os.environ["FLASK_SECRET_KEY"]

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)

app.register_blueprint(appointments_bp)
app.register_blueprint(clinical_docs_bp)
app.register_blueprint(intake_bot_bp)
app.register_blueprint(patient_intake_bp)


# ============================================================
# SIENNA - SYNTHETIC AUTHENTICATION ACCOUNTS
# Local testing only - no real patient information
# ============================================================

demo_users = {

    "admin_demo": {
        "id": 1,
        "role": ROLE_ADMIN,
        "password_hash": hash_password("AdminDemo123!")
    },

    "clinician_demo": {
        "id": 2,
        "role": ROLE_CLINICIAN,
        "assigned_patient_ids": [3],
        "password_hash": hash_password("ClinicianDemo123!")
    },

    "patient_demo": {
        "id": 3,
        "role": ROLE_PATIENT,
        "password_hash": hash_password("PatientDemo123!")
    },

    "frontdesk_demo": {
        "id": 4,
        "role": ROLE_FRONTDESK,
        "password_hash": hash_password("FrontDeskDemo123!")
    }
}


# ============================================================
# HOMEPAGE - HARIS
# ============================================================

@app.route("/")
def home():

    return render_template("index.html")


# ============================================================
# SIENNA - LOGIN AND LOGOUT
# ============================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get("password", "")

        user = demo_users.get(username)

        if user and verify_password(
            user["password_hash"], password
        ):

            login_user({
                **user,
                "username": username
            })

            if user["role"] == ROLE_ADMIN:
                return redirect(
                    url_for("admin_dashboard")
                )

            if user["role"] == ROLE_CLINICIAN:
                return redirect(
                    url_for("clinician_dashboard")
                )

            if user["role"] == ROLE_PATIENT:
                return redirect(
                    url_for("patient_dashboard")
                )

            if user["role"] == ROLE_FRONTDESK:
                return redirect(
                    url_for("frontdesk_dashboard")
                )

        return render_template(
            "login.html",
            error="Invalid username or password."
        ), 401

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():

    logout_user()

    return redirect(url_for("login"))


# ============================================================
# CLINICIAN PORTAL - EAN
# RBAC Protection - SIENNA
# ============================================================

@app.route("/clinician-dashboard")
@role_required(ROLE_CLINICIAN)
def clinician_dashboard():

    return render_template(
        "clinician_dashboard.html"
    )


# ============================================================
# PATIENT PORTAL - JOEL AND TANZEEF
# Patient Record Isolation - SIENNA
# ============================================================

@app.route("/patient-dashboard")
@role_required(ROLE_PATIENT)
def patient_dashboard():

    return render_template(
        "patient_dashboard.html",
        statistics=get_statistics(),
        intakes=filter_patient_records(_intakes)
    )

# ============================================================
# JOEL - PATIENT APPOINTMENT MANAGEMENT
# SIENNA - Patient-specific record isolation
# ============================================================

@app.route("/patient-appointments", methods=["GET"])
@role_required(ROLE_PATIENT)
def patient_appointments():

    appointments, backend = _fetch_appointments()

    if appointments is None:
        return "Appointment database is currently unavailable.", 503

    current_patient_id = session.get("user_id")

    my_appointments = [
        appointment
        for appointment in appointments
        if appointment.get("patient_id") is not None
        and str(appointment["patient_id"]) == str(current_patient_id)
    ]

    return render_template(
        "joel_patient_appointments.html",
        appointments=my_appointments
    )

# ============================================================
# FRONT DESK PORTAL - NICK
# Front Desk Authorization - SIENNA
# ============================================================

@app.route("/frontdesk-dashboard")
@role_required(ROLE_FRONTDESK)
def frontdesk_dashboard():

    return render_template(
        "frontdesk_dashboard.html"
    )


# ============================================================
# ADMIN DASHBOARD - SIENNA
# ============================================================

@app.route("/admin-dashboard")
@app.route("/admin")
@role_required(ROLE_ADMIN)
def admin_dashboard():

    return render_template(
        "admin_dashboard.html"
    )


# ============================================================
# START FLASK APPLICATION
# ============================================================

if __name__ == "__main__":

    app.run(debug=False)
