from datetime import date, timedelta

import pytest

from app.conversation_state import VoiceCallState, normalize_phone, parse_clinic_date
from app.services import canonical_speciality


@pytest.mark.parametrize("spoken", [
    "9876543210",
    "+91 98765 43210",
    "91 9876543210",
    "0 9876543210",
    "My number is nine eight seven six five four three two one zero",
    "Mera number nau aath saat chhe paanch chaar teen do ek shunya hai",
    "मेरा नंबर नौ आठ सात छह पांच चार तीन दो एक शून्य है",
])
def test_indian_phone_formats_normalize_to_e164(spoken):
    assert normalize_phone(spoken) == "+919876543210"


@pytest.mark.parametrize("spoken", ["987654321", "19876543210", "987654321099", "not a phone"])
def test_incomplete_or_extra_phone_digits_are_rejected(spoken):
    assert normalize_phone(spoken) is None


def test_phone_needs_server_observed_readback_and_yes_and_correction_resets_it():
    state = VoiceCallState()
    state.observe_caller("Mera number 9876543210 hai")
    assert state.confirmed_phone is None
    state.observe_caller("haan")  # Before the receptionist readback is not enough.
    assert state.confirmed_phone is None
    state.observe_assistant("Main confirm kar loon, aapka number 98765 43210 hai?")
    state.observe_caller("haan, sahi hai")
    assert state.confirmed_phone == "+919876543210"
    state.observe_caller("Actually mera number 9876543211 hai")
    assert state.confirmed_phone is None
    assert state.pending_phone == "+919876543211"


def test_phone_rejection_discards_candidate():
    state = VoiceCallState()
    state.observe_caller("9876543210")
    state.observe_assistant("Is your number 9876543210 correct?")
    state.observe_caller("No, galat hai")
    assert state.confirmed_phone is None and state.pending_phone is None


def test_mixed_or_hesitant_confirmation_is_not_consent():
    state = VoiceCallState()
    state.pending_booking_slot = 7
    state.observe_caller("Yes, but wait, book it tomorrow instead")
    assert state.confirmed_booking_slot is None
    assert state.pending_booking_slot is None


def test_natural_dates_use_clinic_local_calendar_and_ambiguous_numeric_dates_are_rejected():
    today = date(2026, 11, 27)
    assert parse_clinic_date("aaj", today) == today
    assert parse_clinic_date("kal", today) == today + timedelta(days=1)
    assert parse_clinic_date("parso", today) == today + timedelta(days=2)
    assert parse_clinic_date("next Monday", today) == date(2026, 11, 30)
    assert parse_clinic_date("04/05", today) is None
    assert parse_clinic_date("04/05/2027", today) == date(2027, 5, 4)
    assert parse_clinic_date("kal subah", today) == date(2026, 11, 28)
    assert parse_clinic_date("28 November 2026", today) == date(2026, 11, 28)


@pytest.mark.parametrize("phrase,speciality", [
    ("heart doctor", "Cardiology"),
    ("skin specialist", "Dermatology"),
    ("haddi ke doctor", "Orthopedics"),
    ("bacchon ke doctor", "Pediatrics"),
    ("dimaag ke doctor", "Neurology"),
])
def test_common_indian_speciality_descriptions_map_to_real_directory_terms(phrase, speciality):
    assert canonical_speciality(phrase) == speciality


def test_booking_guard_requires_number_readback_and_final_slot_confirmation():
    state = VoiceCallState()
    state.observe_caller("9876543210")
    state.observe_assistant("Your number is 9876543210, is that correct?")
    state.observe_caller("yes")
    assert state.confirmed_phone == "+919876543210"

    appointment_date = date.today() + timedelta(days=1)
    slot = {"doctor_name": "Dr. Meera Sharma", "date": appointment_date.isoformat(), "start_time": "10:30"}
    state.offered_slots[27] = slot
    spoken_date = f"{appointment_date.strftime('%A %d %B').replace(' 0', ' ')}"
    state.observe_assistant(f"Dr. Meera Sharma, {spoken_date} at 10:30 AM. Your number is 9876543210. Shall I book this appointment?")
    state.observe_caller("yes, book it")
    assert state.confirmed_booking_slot == 27
    state.close()
    assert state.active is False and state.confirmed_phone is None


def test_hindi_final_confirmation_and_cancellation_reference_confirmation():
    state = VoiceCallState()
    state.observe_caller("9876543210")
    state.observe_assistant("आपका नंबर 9876543210 सही है?")
    state.observe_caller("हाँ")
    assert state.confirmed_phone == "+919876543210"

    appointment_date = date.today() + timedelta(days=1)
    state.offered_slots[31] = {"doctor_name":"Dr. Meera Sharma","date":appointment_date.isoformat(),"start_time":"14:00"}
    hindi_date = f"{('सोमवार','मंगलवार','बुधवार','गुरुवार','शुक्रवार','शनिवार','रविवार')[appointment_date.weekday()]} {appointment_date.day} {('', 'जनवरी','फरवरी','मार्च','अप्रैल','मई','जून','जुलाई','अगस्त','सितंबर','अक्टूबर','नवंबर','दिसंबर')[appointment_date.month]}"
    state.observe_assistant(f"Dr. Meera Sharma, {hindi_date} को 2:00 PM, आपका नंबर 9876543210। क्या मैं ये appointment book कर दूँ?")
    state.observe_caller("हाँ")
    assert state.confirmed_booking_slot == 31

    state.offered_cancel_references.add("NX-AB12CD34")
    state.observe_assistant("आपकी appointment का reference NX-AB12CD34 है। क्या मैं इसे cancel कर दूँ?")
    state.observe_caller("हाँ, cancel कर दीजिए")
    assert state.confirmed_cancel_reference == "NX-AB12CD34"

def test_patient_identity_requires_spoken_name_relationship_and_readback():
    state = VoiceCallState()
    state.observe_caller("Mera number 9876543210 hai.")
    state.observe_assistant("Aapka number 9876543210 sahi hai?")
    state.observe_caller("haan")
    assert state.confirmed_phone == "+919876543210"
    state.observe_caller("Main apne papa Ramesh Kumar ke liye appointment chahta hoon.")

    accepted, _ = state.stage_patient_identity("Ramesh Kumar", "parent")
    assert accepted
    state.observe_assistant("Appointment aapke papa Ramesh Kumar ke liye hai, sahi hai?")
    state.observe_caller("haan, sahi hai")
    assert state.confirmed_patient_name == "Ramesh Kumar"
    assert state.confirmed_patient_relationship == "parent"

def test_patient_identity_does_not_assume_caller_is_patient_or_trust_wrong_relation():
    state = VoiceCallState()
    state.observe_caller("9876543210")
    state.observe_assistant("Your number is 9876543210, correct?")
    state.observe_caller("yes")
    accepted, _ = state.stage_patient_identity("Aarav Mehta", "self")
    assert accepted is False
    state.observe_caller("My mother is Nisha Mehta")
    accepted, _ = state.stage_patient_identity("Nisha Mehta", "child")
    assert accepted is False

def test_patient_identity_rejection_does_not_confirm_profile():
    state = VoiceCallState()
    state.observe_caller("9876543210")
    state.observe_assistant("Your number is 9876543210, correct?")
    state.observe_caller("yes")
    state.observe_caller("My father is Ramesh Kumar")
    assert state.stage_patient_identity("Ramesh Kumar", "parent")[0]
    state.observe_assistant("Ramesh Kumar, your father, sahi hai?")
    state.observe_caller("nahi")
    assert state.confirmed_patient_name is None


def test_phone_confirmation_with_number_word_does_not_wipe_state():
    state = VoiceCallState()
    state.observe_caller("9876543210")
    state.observe_assistant("Your number is 9876543210, is that correct?")
    state.observe_caller("Yes, that is my phone number")
    assert state.confirmed_phone == "+919876543210"
    state.observe_caller("Appointment is for my father Ramesh Kumar")
    assert state.stage_patient_identity("Ramesh Kumar", "parent")[0]
    state.observe_assistant("Ramesh Kumar, your father, is that correct?")
    state.observe_caller("yes")
    assert state.confirmed_patient_name == "Ramesh Kumar"
    state.observe_caller("What is my booking reference number?")
    assert state.confirmed_phone == "+919876543210"
    assert state.confirmed_patient_name == "Ramesh Kumar"


def test_same_utterance_phone_and_patient_context_preserved():
    state = VoiceCallState()
    state.observe_caller("My number is 9876543210, booking for my father Ramesh Kumar")
    state.observe_assistant("Your number is 9876543210, is that correct?")
    state.observe_caller("yes, 9876543210")
    assert state.confirmed_phone == "+919876543210"
    assert state.stage_patient_identity("Ramesh Kumar", "parent")[0]


def test_clinic_closed_defaults_to_sunday(monkeypatch):
    from app.services import clinic_closed
    monkeypatch.delenv("CLOSED_WEEKDAYS", raising=False)
    monkeypatch.delenv("CLINIC_CLOSED_DATES", raising=False)
    assert clinic_closed(date(2026, 11, 29)) is True   # Sunday
    assert clinic_closed(date(2026, 11, 30)) is False  # Monday
    monkeypatch.setenv("CLOSED_WEEKDAYS", "")
    assert clinic_closed(date(2026, 11, 29)) is True
    monkeypatch.setenv("CLOSED_WEEKDAYS", "none")
    assert clinic_closed(date(2026, 11, 29)) is False
