import secrets, os
from datetime import date, datetime
from sqlalchemy import select, update, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from .models import Appointment, AppointmentPatientLink, AppointmentSlot, BookingOperation, Doctor, PatientProfile
from .conversation_state import INDIA_TZ, clinic_today, normalize_phone as parse_phone, patient_name_key as canonical_patient_name_key

class DomainError(Exception):
    def __init__(self, status: int, detail: str): self.status, self.detail = status, detail

def normalize_phone(value: str) -> str:
    phone = parse_phone(value)
    if not phone:
        raise DomainError(422, "Enter a valid Indian mobile number. Please say or enter all ten digits clearly.")
    return phone


SPECIALITY_ALIASES = {
    "heart doctor": "Cardiology", "heart specialist": "Cardiology", "cardiac": "Cardiology", "dil ke doctor": "Cardiology", "दिल के डॉक्टर": "Cardiology",
    "skin doctor": "Dermatology", "skin specialist": "Dermatology", "twacha": "Dermatology", "त्वचा": "Dermatology",
    "bone doctor": "Orthopedics", "bone specialist": "Orthopedics", "haddi ke doctor": "Orthopedics", "हड्डी के डॉक्टर": "Orthopedics",
    "child doctor": "Pediatrics", "child specialist": "Pediatrics", "bacchon ke doctor": "Pediatrics", "बच्चों के डॉक्टर": "Pediatrics",
    "brain doctor": "Neurology", "brain specialist": "Neurology", "dimaag ke doctor": "Neurology", "दिमाग के डॉक्टर": "Neurology",
    "general doctor": "General Medicine", "family doctor": "General Medicine", "सामान्य डॉक्टर": "General Medicine",
}


def canonical_speciality(value: str | None) -> str | None:
    if not value:
        return value
    normalized = " ".join(value.casefold().split())
    return SPECIALITY_ALIASES.get(normalized, value)


def clinic_closed(day: date) -> bool:
    raw_weekdays = os.getenv("CLOSED_WEEKDAYS", "").strip()
    if not raw_weekdays:
        weekly = {6}
    elif raw_weekdays.lower() in {"none", "off"}:
        weekly = set()
    else:
        weekly = {int(x) for x in raw_weekdays.split(",") if x.strip().isdigit()}
    holidays = {x.strip() for x in os.getenv("CLINIC_CLOSED_DATES", "").split(",") if x.strip()}
    return day.weekday() in weekly or day.isoformat() in holidays

def available_slots(db: Session, doctor_id: int | None = None, speciality: str | None = None, doctor_name: str | None = None, on_date: date | None = None):
    today = clinic_today()
    query = select(AppointmentSlot, Doctor).join(Doctor).where(AppointmentSlot.status == "available", Doctor.active.is_(True), AppointmentSlot.date >= today)
    if doctor_id: query = query.where(Doctor.id == doctor_id)
    if speciality:
        resolved = canonical_speciality(speciality)
        query = query.where(func.lower(Doctor.speciality) == resolved.lower())
    if doctor_name: query = query.where(func.lower(Doctor.name).contains(doctor_name.lower()))
    if on_date: query = query.where(AppointmentSlot.date == on_date)
    rows = db.execute(query.order_by(AppointmentSlot.date, AppointmentSlot.start_time)).all()
    now = datetime.now(INDIA_TZ).time().replace(tzinfo=None)
    return [(slot, doctor) for slot, doctor in rows if not clinic_closed(slot.date) and (slot.date > today or slot.start_time > now)]

def patient_name_key(value: str) -> str:
    return canonical_patient_name_key(value)


def _patient_profile(db: Session, phone: str, name: str) -> PatientProfile:
    display_name = " ".join(name.split())
    if len(display_name) < 2 or len(display_name) > 120:
        raise DomainError(422, "Please confirm the patient's name (2 to 120 characters).")
    key = patient_name_key(display_name)
    profile = db.scalar(select(PatientProfile).where(PatientProfile.contact_phone_number == phone, PatientProfile.name_key == key))
    if profile:
        return profile
    profile = PatientProfile(contact_phone_number=phone, patient_name=display_name, name_key=key)
    db.add(profile)
    db.flush()
    return profile


def book(db: Session, *, phone_number: str, doctor_id: int, appointment_slot_id: int, confirmed_phone: bool, confirmed_booking: bool, patient_name: str | None = None, relationship_to_booker: str | None = None, idempotency_key: str | None = None):
    if not confirmed_phone or not confirmed_booking: raise DomainError(400, "Phone number and appointment must be explicitly confirmed.")
    phone = normalize_phone(phone_number)
    name_key = patient_name_key(patient_name) if patient_name else None
    if idempotency_key:
        operation = db.get(BookingOperation, idempotency_key)
        if operation:
            prior = db.get(Appointment, operation.appointment_id)
            if prior and prior.phone_number == phone and prior.slot_id == appointment_slot_id and prior.doctor_id == doctor_id and (patient_name_key(prior.patient_name) if prior.patient_name else None) == name_key:
                return appointment_dict(db, prior)
            raise DomainError(409, "This booking retry key was already used for a different request.")
    # A conditional update is the atomic claim. SQLite serializes writers; only one
    # request can transition an available slot to booked.
    result = db.execute(update(AppointmentSlot).where(AppointmentSlot.id == appointment_slot_id, AppointmentSlot.doctor_id == doctor_id, AppointmentSlot.status == "available").values(status="booked"))
    if result.rowcount != 1:
        db.rollback()
        if idempotency_key:
            operation = db.get(BookingOperation, idempotency_key)
            prior = db.get(Appointment, operation.appointment_id) if operation else None
            if prior and prior.phone_number == phone and prior.slot_id == appointment_slot_id and prior.doctor_id == doctor_id and (patient_name_key(prior.patient_name) if prior.patient_name else None) == name_key:
                return appointment_dict(db, prior)
        raise DomainError(409, "That slot is no longer available. Please choose another available time.")
    slot = db.get(AppointmentSlot, appointment_slot_id)
    doctor = db.get(Doctor, doctor_id)
    if not slot or not doctor or not doctor.active:
        db.rollback(); raise DomainError(404, "Doctor or appointment slot was not found.")
    today = clinic_today()
    local_now = datetime.now(INDIA_TZ).time().replace(tzinfo=None)
    if slot.date < today or (slot.date == today and slot.start_time <= local_now):
        db.rollback(); raise DomainError(409, "That appointment time has passed. Please choose a future slot.")
    if clinic_closed(slot.date):
        db.rollback(); raise DomainError(409, "The clinic is closed on that date. Please choose another day.")
    if relationship_to_booker and relationship_to_booker not in {"self", "parent", "child", "spouse", "caregiver", "other"}:
        db.rollback(); raise DomainError(422, "Choose a supported relationship to the patient.")
    profile = _patient_profile(db, phone, patient_name) if patient_name else None
    appt = Appointment(appointment_reference=f"NX-{secrets.token_hex(4).upper()}", patient_name=profile.patient_name if profile else None, phone_number=phone, doctor_id=doctor_id, slot_id=slot.id, appointment_date=slot.date, start_time=slot.start_time, status="confirmed")
    db.add(appt)
    if profile:
        db.flush()
        db.add(AppointmentPatientLink(appointment_id=appt.id, patient_profile_id=profile.id, relationship_to_booker=relationship_to_booker))
    if idempotency_key:
        db.flush()
        db.add(BookingOperation(idempotency_key=idempotency_key, appointment_id=appt.id))
    try: db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            operation = db.get(BookingOperation, idempotency_key)
            prior = db.get(Appointment, operation.appointment_id) if operation else None
            if prior and prior.phone_number == phone and prior.slot_id == appointment_slot_id and prior.doctor_id == doctor_id and (patient_name_key(prior.patient_name) if prior.patient_name else None) == name_key:
                return appointment_dict(db, prior)
        raise DomainError(409, "That slot has already been booked.")
    db.refresh(appt)
    return appointment_dict(db, appt)

def cancel(db: Session, *, phone_number: str, confirmed_phone: bool, confirmed_cancellation: bool, appointment_reference: str | None = None, appointment_id: int | None = None, patient_name: str | None = None):
    if not confirmed_phone or not confirmed_cancellation: raise DomainError(400, "Phone number and cancellation must be explicitly confirmed.")
    if not patient_name or len(patient_name_key(patient_name)) < 2:
        raise DomainError(400, "Identify the named patient before cancelling an appointment on a shared contact number.")
    phone = normalize_phone(phone_number)
    ref = appointment_reference.strip().upper() if appointment_reference else None
    query = select(Appointment).where(Appointment.phone_number == phone, Appointment.status == "confirmed")
    if ref: query = query.where(Appointment.appointment_reference == ref)
    if appointment_id: query = query.where(Appointment.id == appointment_id)
    matches = list(db.scalars(query.order_by(Appointment.appointment_date, Appointment.start_time)))
    if patient_name:
        wanted_name = patient_name_key(patient_name)
        matches = [row for row in matches if patient_name_key(row.patient_name or "") == wanted_name]
    if not matches:
        prior_query = select(Appointment).where(Appointment.phone_number == phone)
        if ref: prior_query = prior_query.where(Appointment.appointment_reference == ref)
        if appointment_id: prior_query = prior_query.where(Appointment.id == appointment_id)
        prior = db.scalar(prior_query)
        if prior and patient_name and patient_name_key(prior.patient_name or "") != patient_name_key(patient_name):
            prior = None
        if prior and prior.status == "cancelled": raise DomainError(409, "That appointment has already been cancelled.")
        if prior and prior.status == "completed": raise DomainError(409, "A completed appointment cannot be cancelled.")
        raise DomainError(404, "No matching active appointment was found for that phone number.")
    if len(matches) > 1: return {"success": False, "requires_selection": True, "appointments": [appointment_dict(db, a, reveal_phone=False) for a in matches]}
    appt = matches[0]
    today = clinic_today()
    local_now = datetime.now(INDIA_TZ).time().replace(tzinfo=None)
    if appt.appointment_date < today or (appt.appointment_date == today and appt.start_time <= local_now):
        raise DomainError(409, "A past appointment cannot be cancelled through this assistant.")
    appt.status = "cancelled"
    slot = db.get(AppointmentSlot, appt.slot_id)
    if slot: slot.status = "available"
    db.commit(); db.refresh(appt)
    return {"success": True, "appointment": appointment_dict(db, appt)}


def appointments_for_phone(db: Session, phone_number: str, patient_name: str):
    """Return active appointments for one named patient under a shared contact number."""
    phone = normalize_phone(phone_number)
    wanted_name = patient_name_key(patient_name)
    rows = db.scalars(select(Appointment).where(Appointment.phone_number == phone, Appointment.status == "confirmed").order_by(Appointment.appointment_date, Appointment.start_time)).all()
    results = []
    for row in rows:
        if patient_name_key(row.patient_name or "") == wanted_name:
            item = appointment_dict(db, row, reveal_phone=False)
            item["patient_name"] = row.patient_name
            results.append(item)
    return results

def appointment_dict(db: Session, appt: Appointment, reveal_phone: bool = True):
    doctor = db.get(Doctor, appt.doctor_id)
    return {"id": appt.id, "appointment_reference": appt.appointment_reference, "patient_name": appt.patient_name if reveal_phone else None, "phone_number": appt.phone_number if reveal_phone else "••••••" + appt.phone_number[-4:], "doctor_id": appt.doctor_id, "doctor_name": doctor.name if doctor else "", "speciality": doctor.speciality if doctor else "", "slot_id": appt.slot_id, "appointment_date": appt.appointment_date.isoformat(), "start_time": appt.start_time.strftime("%H:%M"), "status": appt.status, "created_at": appt.created_at.isoformat()}
