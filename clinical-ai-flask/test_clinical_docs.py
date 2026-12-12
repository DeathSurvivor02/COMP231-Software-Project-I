# ============================================================
# CLINICAL AI SUITE - SOAP DOCUMENTATION & CLINICIAN RBAC TESTS
# COMP231 - Software Development Project I (Group 1)
#
# Module Owner: Ean Bynoe (@DeathSurvivor02)
# Covers:
#   - Draft SOAP generation, editing, and persistence across restarts/refreshes
#   - Clinician approval and finalization workflow
#   - Locking finalized SOAP notes against unauthorized modification
#   - Clinician-only RBAC on /clinician-dashboard and /api/soap/* endpoints
# ============================================================

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import clinical_docs
from app import app


class TestClinicalDocsAndRBAC(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_storage_path = clinical_docs.SOAP_STORAGE_PATH
        clinical_docs.SOAP_STORAGE_PATH = os.path.join(self.temp_dir.name, "soap_notes.json")
        clinical_docs._SOAP_NOTES.clear()

    def tearDown(self):
        clinical_docs._SOAP_NOTES.clear()
        clinical_docs.SOAP_STORAGE_PATH = self.orig_storage_path
        self.temp_dir.cleanup()

    def _login(self, username, password):
        return self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

    def test_unauthenticated_blocked_from_clinician_routes(self):
        self.assertEqual(self.client.get("/clinician-dashboard").status_code, 302)
        self.assertEqual(self.client.get("/api/soap/list").status_code, 401)
        self.assertEqual(self.client.post("/api/soap/generate", json={"transcript": "test"}).status_code, 401)
        self.assertEqual(self.client.post("/api/soap/update", json={"note_id": "X"}).status_code, 401)
        self.assertEqual(self.client.post("/api/soap/finalize", json={"note_id": "X"}).status_code, 401)

    def test_patient_cannot_access_clinician_dashboard_or_soap_apis(self):
        self._login("patient_demo", "PatientDemo123!")
        dash_res = self.client.get(
            "/clinician-dashboard",
            headers={"Accept": "text/html"},
        )
        self.assertEqual(dash_res.status_code, 403)
        self.assertIn("You do not have access to this.", dash_res.get_data(as_text=True))

        api_res = self.client.get("/api/soap/list")
        self.assertEqual(api_res.status_code, 403)
        self.assertEqual(api_res.get_json()["error"], "Access denied")
        self.assertEqual(self.client.post("/api/soap/generate", json={"transcript": "cough"}).status_code, 403)
        self.assertEqual(self.client.post("/api/soap/update", json={"note_id": "X"}).status_code, 403)
        self.assertEqual(self.client.post("/api/soap/finalize", json={"note_id": "X"}).status_code, 403)

    def test_admin_cannot_approve_or_modify_soap_notes(self):
        self._login("admin_demo", "AdminDemo123!")
        self.assertEqual(self.client.get("/clinician-dashboard").status_code, 403)
        self.assertEqual(self.client.post("/api/soap/finalize", json={"note_id": "X"}).status_code, 403)

    def test_clinician_dashboard_renders_with_saved_notes_loader(self):
        self._login("clinician_demo", "ClinicianDemo123!")
        res = self.client.get("/clinician-dashboard")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Saved SOAP Notes", html)
        self.assertIn("loadSavedNotes", html)

    def test_complete_soap_workflow_and_persistence_across_reload(self):
        self._login("clinician_demo", "ClinicianDemo123!")

        # 1. Generate draft SOAP note using synthetic patient data
        gen_res = self.client.post(
            "/api/soap/generate",
            json={
                "patient_name": "Jordan Taylor (Synthetic)",
                "encounter_type": "Outpatient Follow-up",
                "transcript": "Patient reports 3 days of cough. Vitals: BP 120/78 mmHg. Plan: Rest and hydrate.",
            },
        )
        self.assertEqual(gen_res.status_code, 201)
        note = gen_res.get_json()["note"]
        note_id = note["note_id"]
        self.assertEqual(note["status"], "DRAFT")
        self.assertTrue(os.path.exists(clinical_docs.SOAP_STORAGE_PATH))

        # 2. Simulate refresh / server restart by clearing memory and reloading from disk
        clinical_docs._SOAP_NOTES.clear()
        clinical_docs.reload_soap_notes()

        list_res = self.client.get("/api/soap/list")
        self.assertEqual(list_res.status_code, 200)
        notes = list_res.get_json()["notes"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["note_id"], note_id)

        get_res = self.client.get(f"/api/soap/{note_id}")
        self.assertEqual(get_res.status_code, 200)
        self.assertEqual(get_res.get_json()["note"]["patient_name"], "Jordan Taylor (Synthetic)")

        # 3. Edit draft SOAP note and verify edits persist across reload
        upd_res = self.client.post(
            "/api/soap/update",
            json={
                "note_id": note_id,
                "soap": {
                    "subjective": "Edited subjective: 3 days dry cough, mild fatigue.",
                    "plan": "Edited plan: Hydration, rest, follow up in 5 days.",
                },
            },
        )
        self.assertEqual(upd_res.status_code, 200)

        clinical_docs._SOAP_NOTES.clear()
        clinical_docs.reload_soap_notes()
        reopened = self.client.get(f"/api/soap/{note_id}").get_json()["note"]
        self.assertEqual(reopened["soap"]["subjective"], "Edited subjective: 3 days dry cough, mild fatigue.")
        self.assertEqual(reopened["soap"]["plan"], "Edited plan: Hydration, rest, follow up in 5 days.")
        self.assertEqual(reopened["status"], "DRAFT")

        # 4. Approval validation: missing confirmation or clinician name rejected
        bad_fin = self.client.post(
            "/api/soap/finalize",
            json={"note_id": note_id, "clinician_name": "Dr. Ean", "approval_confirmed": False},
        )
        self.assertEqual(bad_fin.status_code, 400)

        bad_fin2 = self.client.post(
            "/api/soap/finalize",
            json={"note_id": note_id, "clinician_name": "", "approval_confirmed": True},
        )
        self.assertEqual(bad_fin2.status_code, 400)

        # 5. Approve & finalize note, then verify persistence across reload
        fin_res = self.client.post(
            "/api/soap/finalize",
            json={"note_id": note_id, "clinician_name": "Dr. Ean", "approval_confirmed": True},
        )
        self.assertEqual(fin_res.status_code, 200)
        finalized = fin_res.get_json()["note"]
        self.assertEqual(finalized["status"], "FINALIZED")
        self.assertEqual(finalized["approved_by"], "Dr. Ean")
        self.assertIsNotNone(finalized["approved_at"])

        clinical_docs._SOAP_NOTES.clear()
        clinical_docs.reload_soap_notes()
        persisted_final = self.client.get(f"/api/soap/{note_id}").get_json()["note"]
        self.assertEqual(persisted_final["status"], "FINALIZED")
        self.assertEqual(persisted_final["approved_by"], "Dr. Ean")

        # 6. Finalized notes cannot be modified
        locked_res = self.client.post(
            "/api/soap/update",
            json={"note_id": note_id, "soap": {"subjective": "Unauthorized edit"}},
        )
        self.assertEqual(locked_res.status_code, 403)

    def test_other_clinician_cannot_read_soap_note(self):
        self._login("clinician_demo", "ClinicianDemo123!")

        response = self.client.post(
            "/api/soap/generate",
            json={"transcript": "Synthetic patient reports headache."}
        )
        self.assertEqual(response.status_code, 201)
        note_id = response.get_json()["note"]["note_id"]

        self.client.post("/logout")

        # Simulate a different authenticated clinician.
        with self.client.session_transaction() as sess:
            sess["user_id"] = 999
            sess["role"] = "clinician"

        response = self.client.get(f"/api/soap/{note_id}")
        self.assertEqual(response.status_code, 404)

if __name__ == "__main__":
    unittest.main()
