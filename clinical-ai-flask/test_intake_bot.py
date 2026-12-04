# ============================================================
# CLINICAL AI SUITE - CONVERSATIONAL INTAKE & RECEPTIONIST TESTS
# COMP231 - Software Development Project I (Group 1)
#
# Module Owner: Tanzeef Ahamed (@TanzeefAhamed)
# Covers:
#   - Story 1.4: Guided intake, missing/unexpected input validation,
#     medical advice guardrail, and summary generation
#   - Story 4 (Iteration 2): AI Receptionist integration with Nick's
#     MySQL appointments module (+ offline fallback), supported
#     appointment feature guidance, and explicit unsupported-request
#     handling.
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
    while candidate.weekday() >= 5:  # Skip Saturday/Sunday
        candidate += timedelta(days=1)
    return candidate


def _next_sunday(hour=11, minute=0):
    candidate = (datetime.now() + timedelta(days=1)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    while candidate.weekday() != 6:
        candidate += timedelta(days=1)
    return candidate


class FakeCursor:
    """In-memory cursor mimicking Nick's MySQL scribeflow_db.appointments queries."""

    def __init__(self, store):
        self.store = store
        self._results = []
        self.lastrowid = None

    def execute(self, query, params=()):
        sql = " ".join(query.strip().split())
        low = sql.lower()

        if low.startswith("select * from appointments where id = %s") or (
            low.startswith("select id, patient_name, clinician, datetime, reason, status from appointments where id = %s")
        ):
            appt_id = params[0]
            self._results = [dict(r) for r in self.store["rows"] if r["id"] == appt_id]
        elif low.startswith("select * from appointments order by") or low.startswith(
            "select id, patient_name, clinician, datetime, reason, status from appointments order by id"
        ) or low == "select * from appointments":
            self._results = [dict(r) for r in self.store["rows"]]
        elif "where clinician = %s and datetime = %s and status = \"scheduled\"" in low or (
            "where lower(clinician) = lower(%s) and datetime = %s and status = \"scheduled\"" in low
        ):
            clinician, dt_str = params
            self._results = [
                {"id": r["id"]}
                for r in self.store["rows"]
                if r["clinician"].lower() == clinician.lower()
                and r["datetime"] == dt_str
                and r["status"] == "scheduled"
            ]
        elif "where id <> %s and lower(clinician) = lower(%s) and datetime = %s and status = \"scheduled\"" in low:
            appt_id, clinician, dt_str = params
            self._results = [
                {"id": r["id"]}
                for r in self.store["rows"]
                if r["id"] != appt_id
                and r["clinician"].lower() == clinician.lower()
                and r["datetime"] == dt_str
                and r["status"] == "scheduled"
            ]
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
        elif low.startswith('update appointments set status = "cancelled" where id = %s'):
            appt_id = params[0]
            for r in self.store["rows"]:
                if r["id"] == appt_id:
                    r["status"] = "cancelled"
            self._results = []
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

    def cursor(self, dictionary=False):
        return FakeCursor(self.store)

    def commit(self):
        pass

    def close(self):
        pass


class TestIntakeAndReceptionistBot(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        intake_bot._sessions.clear()
        intake_bot._intake_records.clear()
        intake_bot._next_intake_id[0] = 1
        intake_bot._fallback_appointments.clear()
        intake_bot._fallback_next_id[0] = 1
        self.fake_db = {"rows": [], "next_id": 1}
        self._db_patcher = patch.object(
            appointments_store,
            "get_db_connection",
            side_effect=self._connect_fake_db,
        )
        self._db_patcher.start()
        self.addCleanup(self._db_patcher.stop)

    def _connect_fake_db(self):
        return FakeMySQLConnection(self.fake_db)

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
            "session_id": sid, "mode": "intake", "message": "Sarah Jenkins"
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
        self.assertEqual(intakes[0]["patient_name"], "Sarah Jenkins")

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

        with patch.object(appointments_store, "get_db_connection", side_effect=self._connect_fake_db):
            # 1. Book via Receptionist chat -> lands in Nick's MySQL table
            self.client.post("/api/bot/mode", json={"session_id": sid, "mode": "receptionist"})
            self.client.post("/api/bot/message", json={"session_id": sid, "message": "Book an appointment"})
            self.client.post("/api/bot/message", json={"session_id": sid, "message": "Sarah Jenkins"})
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

            # Verify Nick's GET /api/appointments returns it in MySQL format
            nick_appts = self.client.get("/api/appointments").get_json()
            self.assertEqual(len(nick_appts), 1)
            self.assertEqual(nick_appts[0]["patient_name"], "Sarah Jenkins")
            self.assertEqual(nick_appts[0]["datetime"], slot1.strftime("%Y-%m-%d %H:%M:%S"))

            # 2. Nick's Front Desk creates a second appointment -> bot sees it immediately
            fd_slot = _next_weekday(hour=11, minute=0, days_ahead=2)
            fd_res = self.client.post("/api/appointments", json={
                "patient_name": "Marcus Vance",
                "clinician": "Dr. Patel",
                "datetime": fd_slot.strftime("%Y-%m-%dT%H:%M"),
                "reason": "Cardiology follow-up",
            })
            self.assertEqual(fd_res.status_code, 201)

            lookup = self.client.post("/api/bot/message", json={
                "session_id": sid, "message": "Check my appointments"
            }).get_json()
            self.assertTrue(lookup["supported"])
            self.assertIn("Sarah Jenkins", lookup["reply"])
            self.assertIn("Marcus Vance", lookup["reply"])

            # 3. Conflict check when trying to double-book Dr. Patel at Nick's slot
            conflict_res = self.client.post("/api/bot/book", json={
                "session_id": sid,
                "patient_name": "Alex Morgan",
                "clinician": "Dr. Patel",
                "datetime": fd_slot.strftime("%Y-%m-%dT%H:%M"),
            })
            self.assertEqual(conflict_res.status_code, 409)

            # 4. Reschedule #1 via Receptionist chat -> reflected in Nick's API
            resched = self.client.post("/api/bot/message", json={
                "session_id": sid,
                "message": f"reschedule #1 to {slot2.strftime('%Y-%m-%dT%H:%M')}",
            }).get_json()
            self.assertIn("rescheduled", resched["reply"].lower())
            updated = self.client.get("/api/appointments").get_json()
            self.assertEqual(updated[0]["datetime"], slot2.strftime("%Y-%m-%d %H:%M:%S"))

            # 5. Cancel #1 via Receptionist chat -> reflected in Nick's API
            cancel = self.client.post("/api/bot/message", json={
                "session_id": sid, "message": "cancel #1"
            }).get_json()
            self.assertIn("cancelled", cancel["reply"].lower())
            after_cancel = self.client.get("/api/appointments").get_json()
            self.assertEqual(after_cancel[0]["status"], "cancelled")

    def test_supported_appointment_feature_questions_and_howto_safety(self):
        sid = "test-supported-queries"
        slot1 = _next_weekday(hour=15, minute=0, days_ahead=2)

        with patch.object(appointments_store, "get_db_connection", side_effect=self._connect_fake_db):
            # Seed one appointment so we verify how-to questions do NOT cancel it
            self.client.post("/api/appointments", json={
                "patient_name": "Sarah Jenkins",
                "clinician": "Dr. Chen",
                "datetime": slot1.strftime("%Y-%m-%dT%H:%M"),
            })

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

            # Ensure the existing appointment remained scheduled!
            appts = self.client.get("/api/appointments").get_json()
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

        # 1. Unsupported service/procedure types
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

        # 2. Unsupported doctors or specialties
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

        # 3. Billing / clinical records / password requests
        bill_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Can I pay my bill or download my SOAP notes?"
        }).get_json()
        self.assertFalse(bill_res["supported"])
        self.assertIn("isn't supported", bill_res["reply"].lower())

        # 4. Emergency requests
        emerg_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "I have severe chest pain, book an emergency appointment"
        }).get_json()
        self.assertFalse(emerg_res["supported"])
        self.assertTrue(emerg_res["guardrail_triggered"])
        self.assertIn("911", emerg_res["reply"])

        # 5. Sunday / closed hours / past-date booking rejection
        sunday_dt = _next_sunday(hour=11, minute=0).strftime("%Y-%m-%dT%H:%M")
        sun_res = self.client.post("/api/bot/book", json={
            "session_id": sid,
            "patient_name": "Sarah Jenkins",
            "clinician": "Dr. Chen",
            "datetime": sunday_dt,
        })
        self.assertEqual(sun_res.status_code, 400)
        self.assertIn("closed on sundays", sun_res.get_json()["error"].lower())

        past_dt = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%dT10:00")
        past_res = self.client.post("/api/bot/book", json={
            "session_id": sid,
            "patient_name": "Sarah Jenkins",
            "clinician": "Dr. Chen",
            "datetime": past_dt,
        })
        self.assertEqual(past_res.status_code, 400)
        self.assertIn("past", past_res.get_json()["error"].lower())

        # 6. Completely off-topic request
        off_res = self.client.post("/api/bot/message", json={
            "session_id": sid, "message": "Order a pizza for me"
        }).get_json()
        self.assertFalse(off_res["supported"])
        self.assertFalse(off_res["valid"])
        self.assertIn("can't help with that request", off_res["reply"].lower())

    def test_offline_fallback_when_mysql_is_unavailable(self):
        sid = "test-offline-fallback"
        slot = _next_weekday(hour=11, minute=15, days_ahead=2)

        with patch.object(
            appointments_store,
            "get_db_connection",
            side_effect=OSError("MySQL server offline"),
        ):
            state_res = self.client.get(f"/api/bot/state?session_id={sid}").get_json()
            self.assertEqual(state_res["appointment_backend"], "fallback_memory")

            book_res = self.client.post("/api/bot/book", json={
                "session_id": sid,
                "patient_name": "John Doe",
                "clinician": "Dr. Rivera",
                "datetime": slot.strftime("%Y-%m-%dT%H:%M"),
                "reason": "Neurology consultation",
            })
            self.assertEqual(book_res.status_code, 201)
            data = book_res.get_json()
            self.assertEqual(data["appointment_backend"], "fallback_memory")
            self.assertEqual(len(data["appointments"]), 1)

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
