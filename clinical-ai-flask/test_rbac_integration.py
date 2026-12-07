
# ============================================================
# CLINICAL AI SUITE - ITERATION 2 SECURITY TESTS
# COMP231 - Software Development Project I
# Module Owner: Sienna
# ============================================================

import unittest

from unittest.mock import patch

from app import app
from clinical_docs import _SOAP_NOTES

from auth import (
    ROLE_ADMIN,
    ROLE_CLINICIAN,
    ROLE_PATIENT,
    ROLE_FRONTDESK
)


class TestRBACIntegration(unittest.TestCase):

    def setUp(self):

        app.config["TESTING"] = True

        self.client = app.test_client()

        original_notes = list(_SOAP_NOTES)

        _SOAP_NOTES.clear()

        self.addCleanup(
            lambda: _SOAP_NOTES.__setitem__(
                slice(None), original_notes
            )
        )


    def authenticate(self, role, user_id):

        with self.client.session_transaction() as session:

            session.clear()

            session["user_id"] = user_id

            session["role"] = role

            session["assigned_patient_ids"] = (
                [3] if role == ROLE_CLINICIAN else []
            )

    def test_joel_appointments_page_restricted_to_patients(self):
        # JOEL - Patient appointment management
        # SIENNA - RBAC
        # HARIS - Integration verification

        for role, user_id in [
            ("admin", 1),
            ("clinician", 2),
            ("frontdesk", 4),
        ]:
            with self.subTest(role=role):
                self.authenticate(role, user_id)

                response = self.client.get("/patient-appointments")

                self.assertEqual(response.status_code, 403)

        # Unauthenticated users must also be rejected
        with self.client.session_transaction() as sess:
            sess.clear()

        response = self.client.get("/patient-appointments")
        self.assertIn(response.status_code, (302, 401))

    @patch("app._fetch_appointments")
    def test_joel_appointments_only_shows_own_records(self, mock_fetch):
        # JOEL - Patient appointment history
        # SIENNA - Patient record isolation
        # HARIS - Integration verification

        mock_fetch.return_value = ([
            {
                "id": 8,
                "patient_id": 3,
                "patient_name": "Elena Rostova",
                "clinician": "Dr. Chen",
                "datetime": "2026-12-16 10:00:00",
                "reason": "Own appointment",
                "status": "scheduled"
            },
            {
                "id": 99,
                "patient_id": 1,
                "patient_name": "Sarah Jenkins",
                "clinician": "Dr. Patel",
                "datetime": "2026-12-17 11:00:00",
                "reason": "Private appointment",
                "status": "scheduled"
            }
        ], "mysql")

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.get("/patient-appointments")

        self.assertEqual(response.status_code, 200)

        html = response.get_data(as_text=True)

        self.assertIn("AP-8", html)
        self.assertIn("Own appointment", html)

        self.assertNotIn("AP-99", html)
        self.assertNotIn("Private appointment", html)
        self.assertNotIn("Sarah Jenkins", html)

    # ========================================================
    # DASHBOARD PERMISSIONS
    # ========================================================

    def test_dashboard_permissions(self):

        dashboards = {
            ROLE_ADMIN: "/admin-dashboard",
            ROLE_CLINICIAN: "/clinician-dashboard",
            ROLE_PATIENT: "/patient-dashboard",
            ROLE_FRONTDESK: "/frontdesk-dashboard"
        }

        users = {
            ROLE_ADMIN: 1,
            ROLE_CLINICIAN: 2,
            ROLE_PATIENT: 3,
            ROLE_FRONTDESK: 4
        }

        for role, user_id in users.items():

            self.authenticate(role, user_id)

            for allowed_role, route in dashboards.items():

                with self.subTest(role=role, route=route):

                    response = self.client.get(route)

                    expected = (
                        200 if role == allowed_role else 403
                    )

                    self.assertEqual(
                        response.status_code,
                        expected
                    )


    def test_unauthenticated_dashboard(self):

        response = self.client.get("/patient-dashboard")

        self.assertEqual(response.status_code, 302)


    # ========================================================
    # AUTHENTICATION
    # ========================================================

    def test_frontdesk_login(self):

        response = self.client.post(
            "/login",
            data={
                "username": "frontdesk_demo",
                "password": "FrontDeskDemo123!"
            }
        )

        self.assertEqual(response.status_code, 302)

        self.assertTrue(
            response.location.endswith(
                "/frontdesk-dashboard"
            )
        )


    def test_invalid_credentials(self):

        response = self.client.post(
            "/login",
            data={
                "username": "patient_demo",
                "password": "incorrect_password"
            }
        )

        self.assertEqual(response.status_code, 401)


    def test_logout(self):

        self.authenticate(ROLE_PATIENT, 3)

        self.client.post("/logout")

        response = self.client.get("/patient-dashboard")

        self.assertEqual(response.status_code, 302)


    # ========================================================
    # PATIENT RECORD SECURITY
    # ========================================================

    def test_patient_only_sees_own_profile(self):

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.get("/api/patients")

        self.assertEqual(response.status_code, 200)

        patients = response.get_json()["patients"]

        self.assertTrue(len(patients) > 0)

        self.assertTrue(all(
            p["patient_id"] == 3
            for p in patients
        ))


    def test_patient_only_sees_own_intakes(self):

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.get("/api/intakes")

        self.assertEqual(response.status_code, 200)

        intakes = response.get_json()["intakes"]

        self.assertTrue(len(intakes) > 0)

        self.assertTrue(all(
            i["patient_id"] == 3
            for i in intakes
        ))


    def test_dashboard_patient_isolation(self):

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.get("/patient-dashboard")

        self.assertEqual(response.status_code, 200)

        html = response.get_data(as_text=True)

        self.assertNotIn("Sarah Jenkins", html)

        self.assertNotIn("David Miller", html)


    def test_patient_cannot_create_other_intake(self):

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.post(
            "/api/intakes",
            json={
                "patient_id": 1,
                "reason_for_visit": "Synthetic test"
            }
        )

        self.assertEqual(response.status_code, 403)


    def test_patient_cannot_modify_other_intake(self):

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.patch(
            "/api/intakes/1/status",
            json={"status": "Completed"}
        )

        self.assertEqual(response.status_code, 403)


    def test_clinician_assigned_patients(self):

        self.authenticate(ROLE_CLINICIAN, 2)

        response = self.client.get("/api/patients")

        self.assertEqual(response.status_code, 200)

        patients = response.get_json()["patients"]

        self.assertTrue(len(patients) > 0)

        self.assertTrue(all(
            p["patient_id"] == 3
            for p in patients
        ))


    def test_admin_cannot_access_intakes(self):

        self.authenticate(ROLE_ADMIN, 1)

        response = self.client.get("/api/intakes")

        self.assertEqual(response.status_code, 403)


    # ========================================================
    # APPOINTMENT AUTHORIZATION
    # ========================================================

    def test_patient_cannot_access_appointments(self):

        self.authenticate(ROLE_PATIENT, 3)

        endpoints = [
            ("GET", "/api/appointments"),
            ("POST", "/api/appointments"),
            ("GET", "/api/appointments/queue"),
            ("PATCH", "/api/appointments/1"),
            ("DELETE", "/api/appointments/1")
        ]

        for method, path in endpoints:

            with self.subTest(method=method, path=path):

                response = self.client.open(
                    path,
                    method=method
                )

                self.assertEqual(response.status_code, 403)


    @patch("appointments.get_db_connection")
    def test_frontdesk_can_access_queue(self, mock_db):

        self.authenticate(ROLE_FRONTDESK, 4)

        cursor = mock_db.return_value.cursor.return_value

        cursor.fetchall.return_value = []

        response = self.client.get(
            "/api/appointments/queue"
        )

        self.assertEqual(response.status_code, 200)

        mock_db.assert_called_once()


    # ========================================================
    # SOAP NOTE AUTHORIZATION
    # ========================================================

    def create_soap_note(self):

        response = self.client.post(
            "/api/soap/generate",
            json={
                "transcript": "Synthetic patient reports headache.",
                "patient_name": "Synthetic Patient"
            }
        )

        self.assertEqual(response.status_code, 201)

        return response.get_json()["note"]["note_id"]


    def test_non_clinicians_cannot_access_soap(self):

        users = [
            (ROLE_ADMIN, 1),
            (ROLE_PATIENT, 3),
            (ROLE_FRONTDESK, 4)
        ]

        endpoints = [
            ("GET", "/api/soap/list"),
            ("POST", "/api/soap/generate"),
            ("POST", "/api/soap/update"),
            ("POST", "/api/soap/finalize")
        ]

        for role, user_id in users:

            self.authenticate(role, user_id)

            for method, path in endpoints:

                with self.subTest(role=role, path=path):

                    response = self.client.open(
                        path,
                        method=method
                    )

                    self.assertEqual(
                        response.status_code, 403
                    )


    def test_clinician_can_edit_draft(self):

        self.authenticate(ROLE_CLINICIAN, 2)

        note_id = self.create_soap_note()

        response = self.client.post(
            "/api/soap/update",
            json={
                "note_id": note_id,
                "soap": {
                    "assessment": "Synthetic draft assessment"
                }
            }
        )

        self.assertEqual(response.status_code, 200)


    def test_clinician_can_finalize_soap(self):

        self.authenticate(ROLE_CLINICIAN, 2)

        note_id = self.create_soap_note()

        response = self.client.post(
            "/api/soap/finalize",
            json={
                "note_id": note_id,
                "clinician_name": "Demo Clinician",
                "approval_confirmed": True
            }
        )

        self.assertEqual(response.status_code, 200)

        note = response.get_json()["note"]

        self.assertEqual(note["status"], "FINALIZED")

        self.assertEqual(note["approved_by_user_id"], 2)


    def test_finalized_note_cannot_be_edited(self):

        self.authenticate(ROLE_CLINICIAN, 2)

        note_id = self.create_soap_note()

        response = self.client.post(
            "/api/soap/finalize",
            json={
                "note_id": note_id,
                "clinician_name": "Demo Clinician",
                "approval_confirmed": True
            }
        )

        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            "/api/soap/update",
            json={
                "note_id": note_id,
                "soap": {
                    "assessment": "Unauthorized modification"
                }
            }
        )

        self.assertEqual(response.status_code, 403)


    def test_approval_must_be_explicit(self):

        self.authenticate(ROLE_CLINICIAN, 2)

        note_id = self.create_soap_note()

        response = self.client.post(
            "/api/soap/finalize",
            json={
                "note_id": note_id,
                "clinician_name": "Demo Clinician",
                "approval_confirmed": "false"
            }
        )

        self.assertEqual(response.status_code, 400)


    def test_clinician_cannot_edit_another_note(self):

        self.authenticate(ROLE_CLINICIAN, 2)

        note_id = self.create_soap_note()

        self.authenticate(ROLE_CLINICIAN, 99)

        response = self.client.post(
            "/api/soap/update",
            json={
                "note_id": note_id,
                "soap": {
                    "assessment": "Unauthorized edit"
                }
            }
        )

        self.assertEqual(response.status_code, 404)


    # ========================================================
    # CHATBOT SECURITY
    # ========================================================

    def test_patient_cannot_assign_appointment_owner(self):

        self.authenticate(ROLE_PATIENT, 3)

        response = self.client.post(
            "/api/bot/appointments/1/assign-owner",
            json={"patient_id": 3}
        )

        self.assertEqual(response.status_code, 403)


    @patch("intake_bot._fetch_appointments")
    def test_chatbot_session_isolation(self, mock_fetch):

        mock_fetch.return_value = ([], "mysql")

        self.authenticate(ROLE_PATIENT, 3)

        first = self.client.get("/api/bot/state")

        self.assertEqual(first.status_code, 200)

        first_id = first.get_json()["session_id"]

        self.authenticate(ROLE_PATIENT, 1)

        second = self.client.get(
            "/api/bot/state",
            query_string={
                "session_id": first_id
            }
        )

        self.assertEqual(second.status_code, 200)

        second_id = second.get_json()["session_id"]

        self.assertNotEqual(first_id, second_id)


    # ========================================================
    # UNAUTHENTICATED API REQUESTS
    # ========================================================

    def test_unauthenticated_api_access(self):

        endpoints = [
            "/api/patients",
            "/api/intakes",
            "/api/appointments",
            "/api/appointments/queue",
            "/api/soap/list",
            "/api/bot/state",
            "/api/bot/intakes"
        ]

        for route in endpoints:

            with self.subTest(route=route):

                response = self.client.get(route)

                self.assertEqual(response.status_code, 401)


if __name__ == "__main__":

    unittest.main(verbosity=2)
