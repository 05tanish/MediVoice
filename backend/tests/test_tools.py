from app.tools import check_doctor_availability, book_appointment, cancel_appointment
from app.database import SessionLocal
from app.models import AppointmentPatientLink, PatientProfile
from app.services import patient_name_key
from sqlalchemy import select

def test_voice_tool_availability_returns_seeded_slots():
    result = check_doctor_availability(speciality="Cardiology")
    assert result["success"] is True
    assert result["count"] > 0
    assert all(slot["speciality"] == "Cardiology" for slot in result["slots"])

def test_voice_tools_require_confirmation_and_enforce_ownership():
    availability = check_doctor_availability(doctor_name="Meera Sharma")
    slot = availability["slots"][0]
    rejected = book_appointment("9876543210",slot["doctor_id"],slot["slot_id"],False,True)
    assert rejected["success"] is False
    booked = book_appointment("9876543210",slot["doctor_id"],slot["slot_id"],True,True,patient_name="Aarav Mehta",relationship_to_booker="self")
    assert booked["success"] is True
    wrong_owner = cancel_appointment("9876543211",True,True,booked["appointment"]["appointment_reference"],patient_name="Aarav Mehta")
    assert wrong_owner["success"] is False
    cancelled = cancel_appointment("9876543210",True,True,booked["appointment"]["appointment_reference"].lower(),patient_name="Aarav Mehta")
    assert cancelled["success"] is True

def test_voice_tool_rejects_invalid_phone_number():
    availability = check_doctor_availability(speciality="Pediatrics")
    slot = availability["slots"][0]
    result = book_appointment("abc",slot["doctor_id"],slot["slot_id"],True,True,patient_name="Invalid Phone")
    assert result["success"] is False

def test_cancellation_requires_selection_for_multiple_owned_appointments():
    options = check_doctor_availability(doctor_name="Meera Sharma")["slots"][:2]
    booked = [book_appointment("9876543213",s["doctor_id"],s["slot_id"],True,True,patient_name="Nisha Kapoor",relationship_to_booker="self") for s in options]
    assert all(item["success"] for item in booked)
    ambiguous = cancel_appointment("9876543213",True,True,patient_name="Nisha Kapoor")
    assert ambiguous["requires_selection"] is True
    assert len(ambiguous["appointments"]) == 2
    assert all(item["phone_number"].endswith("3213") for item in ambiguous["appointments"])

def test_voice_cancellation_preview_never_cancels_without_reference():
    slot=check_doctor_availability(doctor_name="Meera Sharma")["slots"][0]
    booking=book_appointment("9876543214",slot["doctor_id"],slot["slot_id"],True,True,patient_name="Kabir Shah",relationship_to_booker="self")
    preview=cancel_appointment("9876543214",True,False,patient_name="Kabir Shah")
    assert preview["success"] is True and preview["requires_selection"] is True
    assert preview["appointments"][0]["appointment_reference"]==booking["appointment"]["appointment_reference"]
    assert preview["appointments"][0]["status"]=="confirmed"

def test_shared_contact_requires_patient_name_and_never_lists_other_family_members():
    slots = check_doctor_availability(doctor_name="Meera Sharma")["slots"][:2]
    for slot, name, relation in zip(slots, ("Anaya Rao", "Ishaan Rao"), ("child", "child")):
        result = book_appointment("9876543291", slot["doctor_id"], slot["slot_id"], True, True, patient_name=name, relationship_to_booker=relation)
        assert result["success"] is True

    missing_patient = cancel_appointment("9876543291", True, False)
    assert missing_patient["requires_patient"] is True
    assert missing_patient["appointments"] == []

    selected_patient = cancel_appointment("9876543291", True, False, patient_name="Anaya Rao")
    assert selected_patient["requires_selection"] is True
    assert len(selected_patient["appointments"]) == 1
    assert selected_patient["appointments"][0]["appointment_reference"] != ""
    assert selected_patient["appointments"][0]["phone_number"].endswith("3291")

def test_booking_tool_requires_a_named_patient_for_family_safe_booking():
    slot = check_doctor_availability(doctor_name="Meera Sharma")["slots"][0]
    result = book_appointment("9876543292", slot["doctor_id"], slot["slot_id"], True, True)
    assert result["success"] is False and result["requires_patient"] is True

def test_shared_contact_creates_distinct_persistent_profiles_and_appointment_links():
    slots = check_doctor_availability(doctor_name="Meera Sharma")["slots"][:2]
    first = book_appointment("9876543293", slots[0]["doctor_id"], slots[0]["slot_id"], True, True, patient_name="Aarav Mehta", relationship_to_booker="child")
    second = book_appointment("9876543293", slots[1]["doctor_id"], slots[1]["slot_id"], True, True, patient_name="Diya Mehta", relationship_to_booker="child")
    assert first["success"] and second["success"]
    with SessionLocal() as db:
        profiles = db.scalars(select(PatientProfile).where(PatientProfile.contact_phone_number == "+919876543293")).all()
        links = db.scalars(select(AppointmentPatientLink).where(AppointmentPatientLink.appointment_id.in_([first["appointment"]["id"], second["appointment"]["id"]]))).all()
        assert {p.name_key for p in profiles} == {patient_name_key("Aarav Mehta"), patient_name_key("Diya Mehta")}
        assert len(links) == 2
        assert {link.relationship_to_booker for link in links} == {"child"}
