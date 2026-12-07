"""
Clinical Documentation Blueprint (Ean's Role)
Handles transcript entry, SOAP draft generation, editing, persistence and
mandatory clinician approval before finalization.

Iteration 2 security (Sienna): clinician-only endpoints, note ownership,
finalized-note protection and authenticated approval tracking.

"""

from __future__ import annotations

import json
import os
import re
import uuid

from datetime import datetime, timezone
from typing import Any, Dict, List
from flask import Blueprint, jsonify, request, session

from auth import role_required, ROLE_CLINICIAN

clinical_docs_bp = Blueprint("clinical_docs", __name__)

SOAP_STORAGE_PATH = os.environ.get(
    "SOAP_STORE_PATH",
    os.path.join(os.path.dirname(__file__), "data", "soap_notes.json"),
)

_SOAP_NOTES: List[Dict[str, Any]] = []


def _load_notes() -> List[Dict[str, Any]]:
    """Load stored SOAP notes, without replacing them if the file is unreadable."""
    if not os.path.exists(SOAP_STORAGE_PATH):
        _SOAP_NOTES.clear()
        return _SOAP_NOTES
    with open(SOAP_STORAGE_PATH, "r", encoding="utf-8") as f:
        loaded = json.load(f)
    if not isinstance(loaded, list):
        raise ValueError("SOAP storage must contain a list of notes")
    _SOAP_NOTES[:] = loaded
    return _SOAP_NOTES


def _save_notes() -> None:
    """Persist SOAP notes to a local JSON file via an atomic replacement."""
    parent_dir = os.path.dirname(SOAP_STORAGE_PATH)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f"{SOAP_STORAGE_PATH}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(_SOAP_NOTES, f, indent=2)
    os.replace(tmp_path, SOAP_STORAGE_PATH)


def reload_soap_notes() -> List[Dict[str, Any]]:
    """Reload SOAP notes from persistent storage."""
    return _load_notes()


def get_soap_note(note_id: str) -> Dict[str, Any]:
    clean_id = (note_id or "").strip()
    for note in _SOAP_NOTES:
        if note["note_id"] == clean_id:
            return note
    raise KeyError(f"SOAP note '{note_id}' not found.")


_load_notes()


def _extract_section_lines(transcript: str, keywords: List[str]) -> str:
    lines = [ln.strip() for ln in transcript.splitlines() if ln.strip()]
    matched = [
        ln for ln in lines
        if any(
            re.search(rf"\b{kw}\b", ln, re.IGNORECASE)
            for kw in keywords
        )
    ]

    return " ".join(matched) if matched else ""


# ============================================================
# EAN - SOAP NOTE GENERATION
# ============================================================

def generate_draft_soap(
    transcript: str,
    patient_name: str = "Synthetic Patient",
    encounter_type: str = "Outpatient Follow-up"
) -> Dict[str, Any]:

    clean_transcript = (transcript or "").strip()

    if not clean_transcript:
        raise ValueError(
            "Transcript text is required to generate a draft SOAP note."
        )

    subj = _extract_section_lines(
        clean_transcript,
        [
            "pain", "feel", "symptom", "days",
            "week", "headache", "cough", "fever",
            "nausea", "reports", "complains"
        ]
    ) or (
        f"Patient ({patient_name}) presents for "
        f"{encounter_type}. Summary: {clean_transcript[:220]}"
    )

    obj = _extract_section_lines(
        clean_transcript,
        [
            "bp", "hr", "temp", "spo2", "vitals",
            "exam", "lungs", "heart", "afebrile",
            "mmhg", "bpm"
        ]
    ) or "Vitals and examination findings not documented in transcript."

    assess = _extract_section_lines(
        clean_transcript,
        [
            "diagnosis", "assessment", "likely",
            "suspect", "differential", "consistent"
        ]
    ) or "Assessment not documented; clinician review required."

    plan = _extract_section_lines(
        clean_transcript,
        [
            "plan", "prescribe", "follow", "rest",
            "hydrate", "ibuprofen", "acetaminophen",
            "return", "lab", "imaging"
        ]
    ) or "Plan not documented; clinician review required."

    now_iso = datetime.now(timezone.utc).isoformat()
    note = {
        "note_id": f"SOAP-{uuid.uuid4().hex[:8].upper()}",

        "patient_name": (
            patient_name.strip() or "Synthetic Patient"
        ),

        "encounter_type": (
            encounter_type.strip() or "Outpatient Follow-up"
        ),

        "transcript": clean_transcript,

        "soap": {
            "subjective": subj,
            "objective": obj,
            "assessment": assess,
            "plan": plan
        },

        "status": "DRAFT",
        "approved_by": None,
        "approved_at": None,
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    _SOAP_NOTES.append(note)
    _save_notes()
    return note


def update_draft_soap(note_id: str, updates: Dict[str, str]) -> Dict[str, Any]:
    clean_id = (note_id or "").strip()
    if not clean_id:
        raise KeyError("SOAP note ID is required.")

    for note in _SOAP_NOTES:
        if note["note_id"] == clean_id:
            if note["status"] == "FINALIZED":
                raise PermissionError("Finalized SOAP notes are locked and cannot be edited.")
            for section in ("subjective", "objective", "assessment", "plan"):
                if section in updates and updates[section] is not None:
                    note["soap"][section] = str(updates[section]).strip()
            note["updated_at"] = datetime.now(timezone.utc).isoformat()
            _save_notes()
            return note

    raise KeyError(f"SOAP note '{note_id}' not found.")


# ============================================================
# EAN - CLINICIAN APPROVAL AND FINALIZATION
# ============================================================

def approve_and_finalize_soap(
    note_id: str,
    clinician_name: str,
    approval_confirmed: bool = False
) -> Dict[str, Any]:

    if approval_confirmed is not True:

        raise ValueError(
            "Clinician approval confirmation is required before finalization."
        )

    clinician = (clinician_name or "").strip()

    if not clinician:

        raise ValueError(
            "Clinician name/signature is required to finalize."
        )

    clean_id = (note_id or "").strip()
    for note in _SOAP_NOTES:
        if note["note_id"] == clean_id:
            if note["status"] == "FINALIZED":
                return note

            note["status"] = "FINALIZED"
            note["approved_by"] = clinician

            note["approved_at"] = (
                datetime.now(timezone.utc).isoformat()
            )

            note["updated_at"] = note["approved_at"]
            _save_notes()
            return note

    raise KeyError(f"SOAP note '{note_id}' not found.")


# ============================================================
# SIENNA - SOAP NOTE OWNERSHIP
# ============================================================

def owns_soap_note(note_id):
    """Verify that the authenticated clinician owns the note."""

    return any(
        note["note_id"] == note_id
        and note.get("clinician_id") == session["user_id"]
        for note in _SOAP_NOTES
    )


# ============================================================
# SOAP API ENDPOINTS
# SIENNA - CLINICIAN-ONLY AUTHORIZATION
# ============================================================

@clinical_docs_bp.route("/api/soap/list", methods=["GET"])
@role_required(ROLE_CLINICIAN)
def api_list_soap():
    notes = [
        note for note in _SOAP_NOTES
        if note.get("clinician_id") == session["user_id"]
    ]
    notes_desc = sorted(notes, key=lambda n: n.get("updated_at", ""), reverse=True)
    return jsonify({"notes": notes_desc}), 200


@clinical_docs_bp.route("/api/soap/<note_id>", methods=["GET"])
@role_required(ROLE_CLINICIAN)
def api_get_soap(note_id: str):
    # Do not reveal existence/content of notes belonging to other clinicians.
    if not owns_soap_note(note_id):
        return jsonify({"error": "SOAP note not found or access denied."}), 404
    return jsonify({"note": get_soap_note(note_id)}), 200


@clinical_docs_bp.route("/api/soap/generate", methods=["POST"])
@role_required(ROLE_CLINICIAN)
def api_generate_soap():

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({
            "error": "JSON object required."
        }), 400

    transcript = payload.get("transcript", "")
    patient_name = payload.get(
        "patient_name", "Synthetic Patient"
    )

    encounter_type = payload.get(
        "encounter_type", "Outpatient Follow-up"
    )

    if not all(
        isinstance(value, str)
        for value in (
            transcript,
            patient_name,
            encounter_type
        )
    ):

        return jsonify({
            "error": "Text fields required."
        }), 400

    try:

        note = generate_draft_soap(
            transcript=transcript,
            patient_name=patient_name,
            encounter_type=encounter_type
        )

        # SIENNA - Associate note with authenticated clinician
        note["clinician_id"] = session["user_id"]
        _save_notes()

        return jsonify({"note": note}), 201

    except ValueError as exc:

        return jsonify({"error": str(exc)}), 400


@clinical_docs_bp.route("/api/soap/update", methods=["POST"])
@role_required(ROLE_CLINICIAN)
def api_update_soap():

    payload = request.get_json(silent=True)

    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("soap"), dict)
    ):

        return jsonify({
            "error": "JSON object with SOAP edits required."
        }), 400

    note_id = payload.get("note_id", "")

    if not owns_soap_note(note_id):

        return jsonify({
            "error": "SOAP note not found or access denied."
        }), 404

    try:

        note = update_draft_soap(
            note_id=note_id,
            updates=payload["soap"]
        )

        return jsonify({"note": note}), 200

    except PermissionError as exc:

        return jsonify({"error": str(exc)}), 403

    except KeyError as exc:

        return jsonify({"error": str(exc)}), 404


@clinical_docs_bp.route("/api/soap/finalize", methods=["POST"])
@role_required(ROLE_CLINICIAN)
def api_finalize_soap():

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):

        return jsonify({
            "error": "JSON object required."
        }), 400

    note_id = payload.get("note_id", "")

    if not owns_soap_note(note_id):

        return jsonify({
            "error": "SOAP note not found or access denied."
        }), 404

    signature = payload.get("clinician_name", "")

    if not isinstance(signature, str):

        return jsonify({
            "error": "Clinician signature required."
        }), 400

    try:

        note = approve_and_finalize_soap(
            note_id=note_id,
            clinician_name=signature,
            approval_confirmed=(
                payload.get("approval_confirmed") is True
            )
        )

        # SIENNA - Record authenticated approving account
        note["approved_by_user_id"] = session["user_id"]
        _save_notes()

        return jsonify({"note": note}), 200

    except ValueError as exc:

        return jsonify({"error": str(exc)}), 400

    except KeyError as exc:

        return jsonify({"error": str(exc)}), 404
