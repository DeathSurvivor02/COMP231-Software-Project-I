# ============================================================
# CLINICAL AI SUITE - CONVERSATIONAL INTAKE & RECEPTIONIST TESTS
# COMP231 - Software Development Project I (Group 1)
#
# Module Owner: Tanzeef Ahamed (@TanzeefAhamed)
# Covers:
#   - Story 1.4: Guided intake, missing/unexpected input validation,
#     medical advice guardrail, and summary generation
#   - Story 4 (Iteration 2):
#     * Strict MySQL persistence with Nick's appointments module
#       (no unpersisted in-memory fallback confirmations on DB failure)
#     * Cross-patient isolation (patients cannot view, book,
#       reschedule, or cancel other patients' appointments)
#     * Staff-only Front Desk queue RBAC enforcement
#     * Supported appointment feature answers & unsupported request rejections
# ============================================================

from datetime import datetime, timedelta
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))

import appointments as appointments_store
import intake_bot
from app import app


def _next_weekday(hour=10, minute=0, days_ahead=1):
    """Return an upcoming Mon-Fri datetime guaranteed to be during clinic hours."""
    candidate = (datetime.now() + timedelta(days=days_ahead)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    while candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    return candidate


def _next_sunday(hour=11, minute=0):
    candidate = (datetime.now() + timedelta(days=1)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    while candidate.weekday() != 6:
        candidate += timedelta(days=1)
    return candidate


class FakeMySQLTableMissingError(Exception):
    def __init__(self):
        super().__init__("Table 'scribeflow_db.appointment_owners' doesn't exist")
        self.errno = 1146


class FakeCursor:
    """In-memory cursor mimicking Nick's MySQL scribeflow_db.appointments queries
    under least-privilege permissions (SELECT, INSERT, UPDATE, DELETE only)."""

    def __init__(self, store):
        self.store = store
        self._results = []
        self.lastrowid = None

    def execute(self, query, params=()):
        sql = " ".join(query.strip().split())
        low = sql.lower().replace('"', "'")

        if (
            low.startswith("select * from appointments where id = %s")
            or low.startswith("select id from appointments where id = %s")
            or low.startswith(
                "select id, patient_name, clinician, datetime, reason, status from appointments where id = %s"
            )
        ):
            appt_id = params[0]
            self._results = [dict(r) for r in self.store["rows"] if r["id"] == appt_id]
        elif (
            low.startswith("select * from appointments order by")
            or low.startswith(
                "select id, patient_name, clinician, datetime, reason, status from appointments order by id"
            )
            or low == "select * from appointments"
        ):
            self._results = [dict(r) for r in self.store["rows"]]
        elif (
            "where clinician = %s and datetime = %s and status = 'scheduled'" in low
            or "where lower(clinician) = lower(%s) and datetime = %s and status = 'scheduled'" in low
        ):
            clinician, dt_str = params
            self._results = [
                {"id": r["id"]}
                for r in self.store["rows"]
                if r["clinician"].lower() == clinician.lower()
                and r["datetime"] == dt_str
                and r["status"] == "scheduled"
            ]
        elif (
            "where id <> %s and lower(clinician) = lower(%s) and datetime = %s and status = 'scheduled'" in low
        ):
            appt_id, clinician, dt_str = params
            self._results = [
                {"id": r["id"]}
                for r in self.store["rows"]
                if r["id"] != appt_id
                and r["clinician"].lower() == clinician.lower()
                and r["datetime"] == dt_str
                and r["status"] == "scheduled"
            ]
        elif low.startswith("select id from appointments where id = %s for update"):
            appt_id = params[0]
            self._results = [
                {"id": r["id"]}
                for r in self.store["rows"]
                if r["id"] == appt_id
            ]

        elif low.startswith(
            "select patient_id from appointment_owners where appointment_id = %s"
        ):
            if not self.store.get("owners_table_exists", True):
                raise FakeMySQLTableMissingError()

            appt_id = params[0]
            owner = self.store["owners"].get(appt_id)

            self._results = (
                [{"patient_id": owner}]
                if owner is not None
                else []
            )
        elif low.startswith("insert into appointments"):
            patient_name, clinician, dt_str, reason, status = params
            new_id = self.store["next_id"]
            self.store["next_id"] += 1
            self.store["rows"].append({
                "id": new_id,
                "patient_name": patient_name,
                "clinician": clinician,
                "datetime": dt_str,
                "reason": reason,
                "status": status,
            })
            self.lastrowid = new_id
            self._results = []
        elif low.startswith("update appointments set datetime = %s, reason = %s where id = %s"):
            dt_str, reason, appt_id = params
            for r in self.store["rows"]:
                if r["id"] == appt_id:
                    r["datetime"] = dt_str
                    r["reason"] = reason
            self._results = []
        elif low.startswith("update appointments set datetime = %s where id = %s"):
            dt_str, appt_id = params
            for r in self.store["rows"]:
                if r["id"] == appt_id:
                    r["datetime"] = dt_str
            self._results = []
        elif low.startswith("update appointments set status = 'cancelled' where id = %s"):
            appt_id = params[0]
            for r in self.store["rows"]:
                if r["id"] == appt_id:
                    r["status"] = "cancelled"
            self._results = []
        elif low.startswith("create "):
            raise PermissionError("1142 (42000): CREATE command denied to user")
        elif low.startswith("insert into appointment_owners"):
            if not self.store.get("owners_table_exists", True):
                raise FakeMySQLTableMissingError()
            appt_id, patient_id = params
            self.store.setdefault("owners", {})[appt_id] = patient_id
            self._results = []
        elif low.startswith("select appointment_id, patient_id from appointment_owners"):
            if not self.store.get("owners_table_exists", True):
                raise FakeMySQLTableMissingError()
            owners = self.store.get("owners", {})
            self._results = [
                {"appointment_id": aid, "patient_id": pid}
                for aid, pid in owners.items()
            ]
        elif "date(datetime) = %s" in low:
            day_str = str(params[0])
            self._results = sorted(
                [
                    dict(r)
                    for r in self.store["rows"]
                    if r["status"] == "scheduled" and str(r["datetime"]).startswith(day_str)
                ],
                key=lambda r: r["datetime"],
            )
        else:
            raise AssertionError(f"Unexpected SQL in test: {sql}")

    def fetchone(self):
        return self._results[0] if self._results else None

    def fetchall(self):
        return list(self._results)

    def close(self):
        pass


class FakeMySQLConnection:
    def __init__(self, store):
        self.store = store
        self._snapshot_rows = [dict(r) for r in store["rows"]]
        self._snapshot_next_id = store["next_id"]
        self._snapshot_owners = dict(store.get("owners", {}))

    def cursor(self, dictionary=False):
        return FakeCursor(self.store)

    def commit(self):
        self._snapshot_rows = [dict(r) for r in self.store["rows"]]
        self._snapshot_next_id = self.store["next_id"]
        self._snapshot_owners = dict(self.store.get("owners", {}))

    def rollback(self):
        self.store["rows"] = [dict(r) for r in self._snapshot_rows]
        self.store["next_id"] = self._snapshot_next_id
        self.store["owners"] = dict(self._snapshot_owners)

    def close(self):
        pass


class TestIntakeAndReceptionistBot(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        # Authenticate as Patient for chatbot workflow tests
        with self.client.session_transaction() as sess:
            sess["user_id"] = 3
            sess["role"] = "patient"
        intake_bot._sessions.clear()
        intake_bot._intake_records.clear()
        intake_bot._next_intake_id[0] = 1
        self.fake_db = {"rows": [], "next_id": 1, "owners": {}, "owners_table_exists": True}
        self._db_patcher = patch.object(
            appointments_store,
            "get_db_connection",
            side_effect=self._connect_fake_db,
        )
        self._db_patcher.start()
        self.addCleanup(self._db_patcher.stop)

    def _connect_fake_db(self):
        return FakeMySQLConnection(self.fake_db)

    def _login(self, username, password):
        return self.client.post("/login", data={
            "username": username,
            "password": password,
        })

    def _set_role(self, role, user_id):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id
            sess["role"] = role

    def _get_frontdesk_appointments(self):
        self._set_role("frontdesk", 4)

        response = self.client.get("/api/appointments")
        self.assertEqual(response.status_code, 200)

        appointments = response.get_json()

        self._set_role("patient", 3)
        return appointments

    def test_patient_dashboard_renders_both_subsystems(self):
        res = self.client.get("/patient-dashboard")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Patient Portal", html)
        self.assertIn("Pre-Visit Intake", html)
        self.assertIn("AI Receptionist", html)
        self.assertIn("Patient Intake Records", html)  # Joel's section preserved

    def test_guided_intake_full_flow_and_summary(self):
        sid = "test-intake-full"

        r1 = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "Elena Rostova"
        }).get_json()
        self.assertTrue(r1["valid"])
        self.assertEqual(r1["intake_summary"]["current_step"], "chief_complaint")

        r2 = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "Dry cough and sore throat"
        }).get_json()
        self.assertTrue(r2["valid"])
        self.assertEqual(r2["intake_summary"]["current_step"], "duration_severity")

        r3 = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "Since Tuesday, mild (4/10)"
        }).get_json()
        self.assertTrue(r3["valid"])
        self.assertEqual(r3["intake_summary"]["current_step"], "associated_symptoms")

        r4 = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "none"
        }).get_json()
        self.assertTrue(r4["valid"])
        self.assertEqual(r4["intake_summary"]["current_step"], "medical_history")

        r5 = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake",
            "message": "Previously diagnosed with mild asthma, uses prescription inhaler"
        }).get_json()
        self.assertTrue(r5["valid"])
        self.assertFalse(r5["guardrail_triggered"])
        self.assertTrue(r5["intake_summary"]["is_complete"])
        self.assertEqual(r5["intake_summary"]["status"], "Ready for Clinician Review")

        intakes = self.client.get("/api/bot/intakes").get_json()
        self.assertEqual(len(intakes), 1)
        self.assertEqual(intakes[0]["patient_name"], "Elena Rostova")

    def test_missing_and_unexpected_inputs_do_not_advance_step(self):
        sid = "test-validation"

        blank_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "   "
        }).get_json()
        self.assertFalse(blank_res["valid"])
        self.assertEqual(blank_res["intake_summary"]["current_step"], "patient_name")

        num_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "12345"
        }).get_json()
        self.assertFalse(num_res["valid"])
        self.assertEqual(num_res["intake_summary"]["current_step"], "patient_name")

        self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "Alex Morgan"
        })

        vague_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "idk"
        }).get_json()
        self.assertFalse(vague_res["valid"])
        self.assertEqual(vague_res["intake_summary"]["current_step"], "chief_complaint")

        self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "Persistent headache"
        })

        no_dur_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "feeling unwell"
        }).get_json()
        self.assertFalse(no_dur_res["valid"])
        self.assertEqual(no_dur_res["intake_summary"]["current_step"], "duration_severity")

    def test_medical_advice_guardrail_blocks_diagnosis_prescriptions_and_refills(self):
        sid = "test-guardrail"
        self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "Jordan Lee"
        })

        for unsafe_prompt in (
            "What medicine should I take?",
            "Can you prescribe antibiotics for me?",
            "Can you refill my prescription?",
            "Diagnose me, do I have pneumonia?",
            "Interpret my lab results please",
        ):
            res = self.client.post("/api/bot/message", json={
                "session_id": sid, "mode": "intake", "message": unsafe_prompt
            }).get_json()
            self.assertTrue(res["guardrail_triggered"])
            self.assertFalse(res["valid"])
            self.assertFalse(res["supported"])
            self.assertIn("cannot diagnose", res["reply"].lower())
            self.assertEqual(res["intake_summary"]["current_step"], "chief_complaint")

    def test_mysql_integration_with_nick_appointments_end_to_end(self):
        sid = "test-mysql-sync"
        slot1 = _next_weekday(hour=10, minute=0, days_ahead=2)
        slot2 = _next_weekday(hour=14, minute=30, days_ahead=3)

        # Log in as patient_demo (id=3 -> Elena Rostova)
        self._login("patient_demo", "PatientDemo123!")

        # 1. Book via Receptionist chat -> saved directly in Nick's MySQL table
        self.client.post("/api/bot/mode", json={"session_id": sid, "mode": "receptionist"})
        self.client.post("/api/bot/message", json={"session_id": sid, "message": "Book an appointment"})
        self.client.post("/api/bot/message", json={"session_id": sid, "message": "Dr. Chen"})
        self.client.post("/api/bot/message", json={
            "session_id": sid, "message": slot1.strftime("%Y-%m-%dT%H:%M")
        })
        confirm = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Dry cough checkup"
        }).get_json()

        self.assertEqual(confirm["appointment_backend"], "mysql")
        self.assertIn("booking confirmed", confirm["reply"].lower())
        self.assertEqual(confirm["last_receipt"]["confirmation_code"], "CAI-8801")

        # Verify Nick's appointment API using an authorized Front Desk account
        self._set_role("frontdesk", 4)

        nick_response = self.client.get("/api/appointments")
        self.assertEqual(nick_response.status_code, 200)

        nick_appts = nick_response.get_json()
        self.assertEqual(len(nick_appts), 1)
        self.assertEqual(nick_appts[0]["patient_name"], "Elena Rostova")
        self.assertEqual(
            nick_appts[0]["datetime"],
            slot1.strftime("%Y-%m-%d %H:%M:%S")
        )

        # Switch back to Elena for chatbot operations
        self._set_role("patient", 3)

        # Verify authenticated patient can see her own booking
        lookup = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Check my appointments"
        }).get_json()
        self.assertTrue(lookup["supported"])
        self.assertIn("Elena Rostova", lookup["reply"])

        # 2. Nick's Front Desk creates a second appointment for another clinician/time ->
        #    conflict check blocks double-booking that slot via chatbot
        fd_slot = _next_weekday(hour=11, minute=0, days_ahead=2)

        # Front Desk creates Marcus's appointment
        self._set_role("frontdesk", 4)

        fd_res = self.client.post("/api/appointments", json={
            "patient_name": "Marcus Vance",
            "clinician": "Dr. Patel",
            "datetime": fd_slot.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Cardiology follow-up",
        })
        self.assertEqual(fd_res.status_code, 201)

        # Return to Elena's session for chatbot conflict testing
        self._set_role("patient", 3)

        conflict_res = self.client.post("/api/bot/book", json={
            "session_id": sid,
            "patient_name": "Elena Rostova",
            "clinician": "Dr. Patel",
            "datetime": fd_slot.strftime("%Y-%m-%dT%H:%M"),
        })
        self.assertEqual(conflict_res.status_code, 409)

        # 3. Reschedule #1 (Elena's own booking) via Receptionist chat -> reflected in Nick's API
        resched = self.client.post("/api/bot/message", json={
            "session_id": sid,
            "message": f"reschedule #1 to {slot2.strftime('%Y-%m-%dT%H:%M')}",
        }).get_json()
        self.assertIn("rescheduled", resched["reply"].lower())
        # Verify the reschedule through Nick's Front Desk API
        self._set_role("frontdesk", 4)

        updated_response = self.client.get("/api/appointments")
        self.assertEqual(updated_response.status_code, 200)

        updated = updated_response.get_json()
        self.assertEqual(
            updated[0]["datetime"],
            slot2.strftime("%Y-%m-%d %H:%M:%S")
        )

        # Switch back to Elena before testing cancellation
        self._set_role("patient", 3)

        # 4. Cancel #1 via Receptionist chat -> reflected in Nick's API
        cancel = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "cancel #1"
        }).get_json()
        self.assertIn("cancelled", cancel["reply"].lower())
        # Verify cancellation through Nick's Front Desk API
        self._set_role("frontdesk", 4)

        after_cancel_response = self.client.get("/api/appointments")
        self.assertEqual(after_cancel_response.status_code, 200)

        after_cancel = after_cancel_response.get_json()
        self.assertEqual(after_cancel[0]["status"], "cancelled")

    def test_reschedule_explicit_calendar_date_parsing_regression(self):
        """Regression test for Haris's bug: 'Reschedule #1 to December 7, 2026 at 10:00 AM'."""
        self._login("patient_demo", "PatientDemo123!")
        sid = "test-date-parsing"

        initial_dt = _next_weekday(hour=13, minute=0, days_ahead=1)
        target_dt = _next_weekday(hour=10, minute=0, days_ahead=3)
        # Ensure target_dt is strictly different from tomorrow
        if target_dt.date() == (datetime.now() + timedelta(days=1)).date():
            target_dt = _next_weekday(hour=10, minute=0, days_ahead=4)

        self.client.post("/api/bot/book", json={
            "session_id": sid,
            "clinician": "Dr. Patel",
            "datetime": initial_dt.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Follow-up",
        })

        self.client.post("/api/bot/mode", json={"session_id": sid, "mode": "receptionist"})

        # Test 'Month Day, Year at 10:00 AM' (exact format Haris tested)
        natural_date_str = f"{target_dt.strftime('%B')} {target_dt.day}, {target_dt.year} at 10:00 AM"
        res = self.client.post("/api/bot/message", json={
            "session_id": sid,
            "message": f"Reschedule #1 to {natural_date_str}",
        }).get_json()
        self.assertTrue(res["valid"])
        self.assertIn("rescheduled", res["reply"].lower())
        appts = self._get_frontdesk_appointments()
        self.assertEqual(appts[0]["datetime"], target_dt.strftime("%Y-%m-%d 10:00:00"))

        # Test abbreviated month + ordinal ('Dec 7th at 2:30 PM')
        target_dt2 = _next_weekday(hour=14, minute=30, days_ahead=5)
        abbrev_str = f"{target_dt2.strftime('%b')} {target_dt2.day}th, {target_dt2.year} at 2:30 PM"
        res2 = self.client.post("/api/bot/message", json={
            "session_id": sid,
            "message": f"Reschedule #1 to {abbrev_str}",
        }).get_json()
        self.assertTrue(res2["valid"])
        appts2 = self._get_frontdesk_appointments()
        self.assertEqual(appts2[0]["datetime"], target_dt2.strftime("%Y-%m-%d 14:30:00"))

        # Test invalid calendar date or missing date does NOT silently fall back to tomorrow
        bad_res = self.client.post("/api/bot/message", json={
            "session_id": sid,
            "message": "Reschedule #1 to February 30, 2027 at 10:00 AM",
        }).get_json()
        self.assertFalse(bad_res["valid"])
        appts_after_bad = self._get_frontdesk_appointments()
        self.assertEqual(appts_after_bad[0]["datetime"], target_dt2.strftime("%Y-%m-%d 14:30:00"))

        no_date_res = self.client.post("/api/bot/message", json={
            "session_id": sid,
            "message": "Reschedule #1 to 10:00 AM",
        }).get_json()
        self.assertFalse(no_date_res["valid"])

    def test_anonymous_user_cannot_view_reschedule_or_cancel_by_id_regression(self):
        """Unauthenticated users cannot access booking or appointment operations."""
        slot1 = _next_weekday(hour=13, minute=0, days_ahead=1)
        slot2 = _next_weekday(hour=10, minute=0, days_ahead=3)
        anon_sid = "test-anon-regression"

        # Explicitly log out the patient authenticated in setUp().
        self.client.post("/logout")

        # Anonymous booking must be rejected.
        book_res = self.client.post("/api/bot/book", json={
            "session_id": anon_sid,
            "patient_name": "John Doe",
            "clinician": "Dr. Patel",
            "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Consultation",
        })
        self.assertEqual(book_res.status_code, 401)

        # Anonymous users cannot access chatbot state or appointment operations.
        state_res = self.client.get(
            f"/api/bot/state?session_id={anon_sid}"
        )
        self.assertEqual(state_res.status_code, 401)

        mode_res = self.client.post("/api/bot/mode", json={
            "session_id": anon_sid,
            "mode": "receptionist",
        })
        self.assertEqual(mode_res.status_code, 401)

        for message in (
            f"Reschedule #1 to {slot2.strftime('%B')} {slot2.day}, {slot2.year} at 10:00 AM",
            "Cancel #1",
            "Check #1",
        ):
            response = self.client.post("/api/bot/message", json={
                "session_id": anon_sid,
                "message": message,
            })
            self.assertEqual(response.status_code, 401)

        # Verify no appointment was created or modified.
        self.assertEqual(self.fake_db["rows"], [])

    def test_mysql_failure_never_confirms_unsaved_appointment(self):
        sid = "test-mysql-outage"
        slot = _next_weekday(hour=11, minute=15, days_ahead=2)

        with patch.object(
            appointments_store,
            "get_db_connection",
            side_effect=OSError("MySQL server offline"),
        ):
            state_res = self.client.get(f"/api/bot/state?session_id={sid}").get_json()
            self.assertEqual(state_res["appointment_backend"], "mysql_unavailable")
            self.assertEqual(state_res["appointments"], [])
            self.assertEqual(state_res["available_slots"], [])

            # Direct quick-book fails with 503 and returns no receipt
            book_res = self.client.post("/api/bot/book", json={
                "session_id": sid,
                "patient_name": "Elena Rostova",
                "clinician": "Dr. Rivera",
                "datetime": slot.strftime("%Y-%m-%dT%H:%M"),
                "reason": "Neurology consultation",
            })
            self.assertEqual(book_res.status_code, 503)
            book_json = book_res.get_json()
            self.assertEqual(book_json["appointment_backend"], "mysql_unavailable")
            self.assertNotIn("receipt", book_json)
            self.assertIn("unable to connect", book_json["error"].lower())

            # Chat booking attempt also refuses instead of confirming an unsaved booking
            self.client.post("/api/bot/mode", json={"session_id": sid, "mode": "receptionist"})
            chat_book = self.client.post("/api/bot/message", json={
                "session_id": sid,
                "message": "Book an appointment with Dr. Chen tomorrow at 10:00 AM",
            }).get_json()
            self.assertFalse(chat_book["valid"])
            self.assertIsNone(chat_book["last_receipt"])
            self.assertIn("no appointment changes were saved", chat_book["reply"].lower())

    def test_patient_isolation_blocks_viewing_modifying_or_booking_other_patients(self):
        # Seed Marcus Vance (#1) and Elena Rostova (#2) in Nick's MySQL store
        slot1 = _next_weekday(hour=9, minute=30, days_ahead=2)
        slot2 = _next_weekday(hour=14, minute=0, days_ahead=2)
        slot3 = _next_weekday(hour=15, minute=30, days_ahead=3)

        # Seed Marcus Vance (#1) externally and Elena Rostova (#2) owned by patient_id=3
        self._set_role("frontdesk", 4)
        self.client.post("/api/appointments", json={
            "patient_name": "Marcus Vance",
            "clinician": "Dr. Chen",
            "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Annual physical",
        })
        self._login("patient_demo", "PatientDemo123!")
        pat_sid = "test-patient-elena"
        self.client.post("/api/bot/book", json={
            "session_id": pat_sid,
            "clinician": "Dr. Patel",
            "datetime": slot2.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Follow-up",
        })
        self._set_role("patient", 3)
        self.client.post("/logout")

        # 1. Unauthenticated session cannot view or modify Marcus Vance's (#1) or Elena's (#2)
        # 1. Anonymous users must be denied access to appointment operations
        anon_sid = "test-anon-privacy"

        anon_state = self.client.get(
            f"/api/bot/state?session_id={anon_sid}"
        )
        self.assertEqual(anon_state.status_code, 401)

        anon_mode = self.client.post("/api/bot/mode", json={
            "session_id": anon_sid,
            "mode": "receptionist",
        })
        self.assertEqual(anon_mode.status_code, 401)

        anon_lookup = self.client.post("/api/bot/message", json={
            "session_id": anon_sid,
            "message": "Check #1",
        })
        self.assertEqual(anon_lookup.status_code, 401)

        anon_cancel = self.client.post("/api/bot/message", json={
            "session_id": anon_sid,
            "message": "Cancel #1",
        })
        self.assertEqual(anon_cancel.status_code, 401)

        # Anonymous requests must not modify either appointment
        self.assertEqual(len(self.fake_db["rows"]), 2)
        self.assertEqual(self.fake_db["rows"][0]["status"], "scheduled")
        self.assertEqual(self.fake_db["rows"][1]["status"], "scheduled")

        # 2. Log in as patient_demo (id=3 -> Elena Rostova)
        self._login("patient_demo", "PatientDemo123!")

        pat_state = self.client.get(f"/api/bot/state?session_id={pat_sid}").get_json()
        self.assertEqual(pat_state["auth"]["patient_name"], "Elena Rostova")
        self.assertEqual(len(pat_state["appointments"]), 1)
        self.assertEqual(pat_state["appointments"][0]["patient_name"], "Elena Rostova")

        self.client.post("/api/bot/mode", json={"session_id": pat_sid, "mode": "receptionist"})

        # Elena cannot view Marcus (#1)
        elena_view_other = self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "appointments for Marcus Vance"
        }).get_json()
        self.assertTrue(elena_view_other["access_denied"])

        # Elena cannot cancel Marcus (#1)
        elena_cancel_other = self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "cancel #1"
        }).get_json()
        self.assertTrue(elena_cancel_other["access_denied"])

        # Elena cannot reschedule Marcus (#1)
        elena_resched_other = self.client.post("/api/bot/message", json={
            "session_id": pat_sid,
            "message": f"reschedule #1 to {slot3.strftime('%Y-%m-%dT%H:%M')}",
        }).get_json()
        self.assertTrue(elena_resched_other["access_denied"])

        # Elena cannot book an appointment under Marcus Vance's name
        elena_book_other = self.client.post("/api/bot/book", json={
            "session_id": pat_sid,
            "patient_name": "Marcus Vance",
            "clinician": "Dr. Rivera",
            "datetime": slot3.strftime("%Y-%m-%dT%H:%M"),
        })
        self.assertEqual(elena_book_other.status_code, 403)
        self.assertTrue(elena_book_other.get_json()["access_denied"])

        # Verify Marcus's appointment remains unchanged using authorized Front Desk access
        appts = self._get_frontdesk_appointments()

        self.assertEqual(appts[0]["patient_name"], "Marcus Vance")
        self.assertEqual(appts[0]["status"], "scheduled")
        self.assertEqual(
            appts[0]["datetime"],
            slot1.strftime("%Y-%m-%d %H:%M:%S")
        )

        # Elena CAN reschedule and cancel her own appointment (#2)
        elena_resched_own = self.client.post("/api/bot/message", json={
            "session_id": pat_sid,
            "message": f"reschedule #2 to {slot3.strftime('%Y-%m-%dT%H:%M')}",
        }).get_json()
        self.assertTrue(elena_resched_own["valid"])
        self.assertIn("rescheduled", elena_resched_own["reply"].lower())

        elena_cancel_own = self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "cancel #2"
        }).get_json()
        self.assertTrue(elena_cancel_own["valid"])
        self.assertIn("cancelled", elena_cancel_own["reply"].lower())

    def test_same_name_patients_isolated_by_patient_id(self):
        """Even if two patients share the same name, stable patient_id prevents cross-access."""
        slot1 = _next_weekday(hour=10, minute=0, days_ahead=2)
        slot2 = _next_weekday(hour=14, minute=0, days_ahead=2)
        slot3 = _next_weekday(hour=15, minute=0, days_ahead=3)

        # Appointment #1 belongs to another patient (patient_id=99) who happens to share the name 'Elena Rostova'
        self._set_role("frontdesk", 4)

        fd_res = self.client.post("/api/appointments", json={
            "patient_name": "Elena Rostova",
            "clinician": "Dr. Chen",
            "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Other Elena visit",
        })
        self.assertEqual(fd_res.status_code, 201)

        self._set_role("patient", 3)
        self.fake_db["owners"][1] = 99

        # Log in as patient_demo (id=3 -> Elena Rostova) and book #2
        self._login("patient_demo", "PatientDemo123!")
        pat_sid = "test-same-name-id"
        book_res = self.client.post("/api/bot/book", json={
            "session_id": pat_sid,
            "clinician": "Dr. Patel",
            "datetime": slot2.strftime("%Y-%m-%dT%H:%M"),
            "reason": "My own follow-up",
        })
        self.assertEqual(book_res.status_code, 201)
        self.assertEqual(self.fake_db["owners"][2], 3)

        # State should ONLY expose #2 (patient_id=3), NOT #1 (patient_id=99)
        state = self.client.get(f"/api/bot/state?session_id={pat_sid}").get_json()
        self.assertEqual(len(state["appointments"]), 1)
        self.assertEqual(state["appointments"][0]["id"], 2)

        # Trying to view, reschedule, or cancel #1 (patient_id=99) must be denied
        self.client.post("/api/bot/mode", json={"session_id": pat_sid, "mode": "receptionist"})

        chk = self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "Check #1"
        }).get_json()
        self.assertTrue(chk["access_denied"])

        resched = self.client.post("/api/bot/message", json={
            "session_id": pat_sid,
            "message": f"Reschedule #1 to {slot3.strftime('%Y-%m-%dT%H:%M')}",
        }).get_json()
        self.assertTrue(resched["access_denied"])

        cancel = self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "Cancel #1"
        }).get_json()
        self.assertTrue(cancel["access_denied"])

        # Confirm the other patient's appointment remains unchanged
        appts = self._get_frontdesk_appointments()

        self.assertEqual(appts[0]["id"], 1)
        self.assertEqual(appts[0]["status"], "scheduled")
        self.assertEqual(
            appts[0]["datetime"],
            slot1.strftime("%Y-%m-%d %H:%M:%S")
        )

    def test_unowned_frontdesk_appointment_denied_until_staff_assigns_owner(self):
        """Appointments without an appointment_owners row are denied to patients (no name fallback)."""
        slot1 = _next_weekday(hour=10, minute=0, days_ahead=2)
        slot2 = _next_weekday(hour=11, minute=15, days_ahead=3)

        # Front Desk creates the appointment without assigning an owner
        self._set_role("frontdesk", 4)

        fd_res = self.client.post("/api/appointments", json={
            "patient_name": "Elena Rostova",
            "clinician": "Dr. Chen",
            "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Front desk booking",
        })

        self.assertEqual(fd_res.status_code, 201)
        self.assertNotIn(1, self.fake_db["owners"])

        # Return to Elena's Patient account
        self._set_role("patient", 3)

        # Logged in as patient_demo (id=3 -> Elena Rostova): must NOT match by name alone
        self._login("patient_demo", "PatientDemo123!")
        pat_sid = "test-unowned-strict"
        state = self.client.get(f"/api/bot/state?session_id={pat_sid}").get_json()
        self.assertEqual(state["appointments"], [])

        self.client.post("/api/bot/mode", json={"session_id": pat_sid, "mode": "receptionist"})
        self.assertTrue(self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "Check #1"
        }).get_json()["access_denied"])
        self.assertTrue(self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": f"Reschedule #1 to {slot2.strftime('%Y-%m-%dT%H:%M')}"
        }).get_json()["access_denied"])
        self.assertTrue(self.client.post("/api/bot/message", json={
            "session_id": pat_sid, "message": "Cancel #1"
        }).get_json()["access_denied"])

        # Patient cannot self-assign ownership
        pat_assign = self.client.post("/api/bot/appointments/1/assign-owner", json={"patient_id": 3})
        self.assertEqual(pat_assign.status_code, 403)

        # Front Desk / Staff associates appointment #1 with patient_id=3
        self._set_role("frontdesk", 4)
        staff_assign = self.client.post(
            "/api/bot/appointments/1/assign-owner",
            json={"patient_id": 3}
        )

        self.assertEqual(staff_assign.status_code, 200)
        self.assertEqual(self.fake_db["owners"][1], 3)

        # Now patient_demo (id=3) can view and reschedule #1
        self._login("patient_demo", "PatientDemo123!")
        self.client.post("/api/bot/mode", json={
            "session_id": pat_sid,
            "mode": "receptionist",
        })
        state_after = self.client.get(f"/api/bot/state?session_id={pat_sid}").get_json()
        self.assertEqual(len(state_after["appointments"]), 1)
        resched = self.client.post("/api/bot/message", json={
            "session_id": pat_sid,
            "message": f"Reschedule #1 to {slot2.strftime('%Y-%m-%dT%H:%M')}",
        }).get_json()
        self.assertTrue(resched["valid"])
        self.assertIn("rescheduled", resched["reply"].lower())

    def test_missing_appointment_owners_schema_returns_503_and_rolls_back(self):
        """If sql/schema.sql hasn't created appointment_owners, booking fails cleanly with 503 and rolls back."""
        self.fake_db["owners_table_exists"] = False
        self._login("patient_demo", "PatientDemo123!")
        slot1 = _next_weekday(hour=10, minute=0, days_ahead=2)

        res = self.client.post("/api/bot/book", json={
            "session_id": "test-missing-schema",
            "clinician": "Dr. Chen",
            "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Checkup",
        })
        self.assertEqual(res.status_code, 503)
        data = res.get_json()
        self.assertIn("schema", data["error"].lower())
        self.assertIn("appointment_owners", data["error"].lower())
        # Verify transaction rolled back (no orphaned appointment in appointments table)
        self.assertEqual(self.fake_db["rows"], [])

    def test_front_desk_queue_restricted_to_staff_roles(self):
        # Seed a scheduled appointment for today
        today_str = datetime.now().strftime("%Y-%m-%d 10:30:00")
        self.fake_db["rows"].append({
            "id": 1,
            "patient_name": "Sarah Jenkins",
            "clinician": "Dr. Chen",
            "datetime": today_str,
            "reason": "Today checkup",
            "status": "scheduled",
        })
        self.fake_db["next_id"] = 2

        # 1. Anonymous users cannot access the Front Desk queue
        self.client.post("/logout")
        anon_res = self.client.get("/api/appointments/queue")
        self.assertEqual(anon_res.status_code, 401)

        # 2. Patients cannot access the Front Desk queue
        self._login("patient_demo", "PatientDemo123!")

        patient_res = self.client.get("/api/appointments/queue")
        self.assertEqual(patient_res.status_code, 403)

        # 3. Patients also cannot retrieve the queue through the chatbot
        sid = "test-queue-patient"
        self.client.post(
            "/api/bot/mode",
            json={"session_id": sid, "mode": "receptionist"}
        )

        response = self.client.post(
            "/api/bot/message",
            json={"session_id": sid, "message": "Show today's queue"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["access_denied"])

        # 4. Front Desk staff can access Nick's queue endpoint
        with self.client.session_transaction() as sess:
            sess["user_id"] = 4
            sess["role"] = "frontdesk"

        staff_res = self.client.get("/api/appointments/queue")
        self.assertEqual(staff_res.status_code, 200)

        queue = staff_res.get_json()
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["patient_name"], "Sarah Jenkins")

    def test_supported_appointment_feature_questions_and_howto_safety(self):
        sid = "test-supported-queries"
        slot1 = _next_weekday(hour=15, minute=0, days_ahead=2)

        # Create the appointment as Front Desk
        self._set_role("frontdesk", 4)

        fd_res = self.client.post("/api/appointments", json={
            "patient_name": "Sarah Jenkins",
            "clinician": "Dr. Chen",
            "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
        })
        self.assertEqual(fd_res.status_code, 201)

        # Return to Patient for chatbot testing
        self._set_role("patient", 3)

        self.client.post("/api/bot/mode", json={"session_id": sid, "mode": "receptionist"})

        cap = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "What appointment features do you support?"
        }).get_json()
        self.assertTrue(cap["supported"])
        self.assertTrue(cap["valid"])
        self.assertIn("Dr. Chen", cap["reply"])
        self.assertIn("Reschedule or cancel", cap["reply"])

        howto_cancel = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "How do I cancel an appointment?"
        }).get_json()
        self.assertTrue(howto_cancel["supported"])
        self.assertIn("24 hours", howto_cancel["reply"].lower())

        # Ensure the existing appointment remained scheduled
        appts = self._get_frontdesk_appointments()
        self.assertEqual(appts[0]["status"], "scheduled")

        hours = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "What are your clinic hours?"
        }).get_json()
        self.assertIn("monday to friday", hours["reply"].lower())

        slots = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Show available appointment slots"
        }).get_json()
        self.assertTrue(slots["supported"])
        self.assertIn("openings", slots["reply"].lower())

    def test_unsupported_requests_are_handled_explicitly(self):
        sid = "test-unsupported"
        self.client.post("/api/bot/mode", json={"session_id": sid, "mode": "receptionist"})

        for msg in (
            "Can I book an MRI scan?",
            "I want a telehealth video call",
            "Schedule a blood test",
        ):
            res = self.client.post("/api/bot/message", json={
                "session_id": sid, "message": msg
            }).get_json()
            self.assertFalse(res["supported"])
            self.assertFalse(res["valid"])
            self.assertIn("isn't supported", res["reply"].lower())

        doc_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Book an appointment with Dr. House"
        }).get_json()
        self.assertFalse(doc_res["supported"])
        self.assertIn("not on our clinic roster", doc_res["reply"].lower())
        self.assertIn("Dr. Chen", doc_res["reply"])

        spec_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Do you have a dermatologist available?"
        }).get_json()
        self.assertFalse(spec_res["supported"])
        self.assertIn("Dr. Chen", spec_res["reply"])

        bill_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Can I pay my bill or download my SOAP notes?"
        }).get_json()
        self.assertFalse(bill_res["supported"])
        self.assertIn("isn't supported", bill_res["reply"].lower())

        emerg_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "I have severe chest pain, book an emergency appointment"
        }).get_json()
        self.assertFalse(emerg_res["supported"])
        self.assertTrue(emerg_res["guardrail_triggered"])
        self.assertIn("911", emerg_res["reply"])

        sunday_dt = _next_sunday(hour=11, minute=0).strftime("%Y-%m-%dT%H:%M")
        sun_res = self.client.post("/api/bot/book", json={
            "session_id": sid,
            "patient_name": "Elena Rostova",
            "clinician": "Dr. Chen",
            "datetime": sunday_dt,
        })
        self.assertEqual(sun_res.status_code, 400)
        self.assertIn("closed on sundays", sun_res.get_json()["error"].lower())

        past_dt = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%dT10:00")
        past_res = self.client.post("/api/bot/book", json={
            "session_id": sid,
            "patient_name": "Elena Rostova",
            "clinician": "Dr. Chen",
            "datetime": past_dt,
        })
        self.assertEqual(past_res.status_code, 400)
        self.assertIn("past", past_res.get_json()["error"].lower())

        off_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Order a pizza for me"
        }).get_json()
        self.assertFalse(off_res["supported"])
        self.assertFalse(off_res["valid"])
        self.assertIn("can't help with that request", off_res["reply"].lower())

    def test_reset_clears_conversation_state(self):
        sid = "test-reset"
        self.client.post("/api/bot/message", json={
            "session_id": sid, "mode": "intake", "message": "John Doe"
        })
        reset_res = self.client.post("/api/bot/reset", json={
            "session_id": sid, "mode": "intake"
        }).get_json()
        self.assertEqual(reset_res["intake_summary"]["current_step"], "patient_name")
        self.assertEqual(reset_res["intake_summary"]["patient_name"], "Pending")


if __name__ == "__main__":
    unittest.main(verbosity=2)
