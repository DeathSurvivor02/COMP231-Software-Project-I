import unittest
from unittest.mock import MagicMock, patch

from flask import Flask
from appointments import appointments_bp


class TestAppointmentRescheduling(unittest.TestCase):

    def setUp(self):
        # Create a Flask test application.
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "local-test-secret"
        self.app.register_blueprint(appointments_bp)
        self.client = self.app.test_client()

        # Simulate a logged-in Front Desk employee.
        with self.client.session_transaction() as sess:
            sess["user_id"] = 4
            sess["role"] = "frontdesk"

        # Simulate an existing appointment (#7).
        self.existing_appointment = {
            "id": 7,
            "patient_name": "Elena Rostova",
            "clinician": "Dr. Patel",
            "datetime": "2026-12-09 15:00:00",
            "reason": "Routine Follow Up",
            "status": "scheduled"
        }

    @patch("appointments.get_db_connection")
    def test_conflicting_reschedule_returns_409(self, mock_connection):
        # Arrange: Create a fake MySQL connection and cursor.
        conn = MagicMock()
        cursor = MagicMock()
        mock_connection.return_value = conn
        conn.cursor.return_value = cursor

        # First fetch: appointment #7 exists.
        # Second fetch: another appointment occupies the requested slot.
        cursor.fetchone.side_effect = [
            self.existing_appointment,
            {"id": 4}
        ]

        # Act: Try to reschedule #7 into #4's occupied slot.
        response = self.client.patch(
            "/api/appointments/7",
            json={"datetime": "2026-12-09T11:00:00"}
        )

        # Assert: The API rejects the conflict.
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.get_json()["error"],
            "Clinician already booked at that time"
        )

        # The application must not update the database.
        self.assertFalse(
            any(
                "UPDATE appointments" in call.args[0]
                for call in cursor.execute.call_args_list
            )
        )
        conn.commit.assert_not_called()

    @patch("appointments.get_db_connection")
    def test_valid_reschedule_returns_200(self, mock_connection):
        conn = MagicMock()
        cursor = MagicMock()
        mock_connection.return_value = conn
        conn.cursor.return_value = cursor

        updated_appointment = {
            **self.existing_appointment,
            "datetime": "2026-12-10 14:00:00"
        }

        # First fetch: original appointment.
        # Second fetch: no conflicting appointment.
        # Third fetch: updated appointment.
        cursor.fetchone.side_effect = [
            self.existing_appointment,
            None,
            updated_appointment
        ]

        response = self.client.patch(
            "/api/appointments/7",
            json={"datetime": "2026-12-10T14:00:00"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["datetime"],
            "2026-12-10 14:00:00"
        )
        conn.commit.assert_called_once()

        # Confirm the UPDATE query was executed.
        self.assertTrue(
            any(
                "UPDATE appointments" in call.args[0]
                for call in cursor.execute.call_args_list
            )
        )

    @patch("appointments.get_db_connection")
    def test_conflict_does_not_modify_database(self, mock_connection):
        conn = MagicMock()
        cursor = MagicMock()
        mock_connection.return_value = conn
        conn.cursor.return_value = cursor

        cursor.fetchone.side_effect = [
            self.existing_appointment,
            {"id": 4}
        ]

        response = self.client.patch(
            "/api/appointments/7",
            json={"datetime": "2026-12-09T11:00:00"}
        )

        self.assertEqual(response.status_code, 409)
        conn.commit.assert_not_called()
        cursor.close.assert_called_once()
        conn.close.assert_called_once()
