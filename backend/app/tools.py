"""Voice tool business adapters. Invoke these from the Pipecat/Gemini function handler."""
from .database import SessionLocal
from .services import available_slots, book, cancel, appointments_for_phone, clinic_closed
from .conversation_state import parse_clinic_date, clinic_today

def check_doctor_availability(doctor_name: str | None = None, speciality: str | None = None, date_text: str | None = None):
    """Check actual future slots using a clear natural or ISO date."""
    with SessionLocal() as db:
        wanted = parse_clinic_date(date_text) if date_text else None
        if date_text and wanted is None:
            return {"success":False,"clarification_required":True,"message":"I could not safely resolve that date. Ask the caller to say the day and month, or a clear weekday."}
        if wanted and wanted < clinic_today():
            return {"success":False,"clarification_required":True,"message":"That date has passed. Ask which future date they prefer."}
        if wanted and clinic_closed(wanted):
            return {"success":True,"closed":True,"slots":[],"count":0,"message":"The clinic is closed that day. Ask if another date would work."}
        results = available_slots(db, speciality=speciality, doctor_name=doctor_name, on_date=wanted)
        slots = [{"slot_id":s.id,"doctor_id":d.id,"doctor_name":d.name,"speciality":d.speciality,"date":s.date.isoformat(),"start_time":s.start_time.strftime("%H:%M"),"fee_inr":d.consultation_fee} for s,d in results[:12]]
        return {"success":True,"slots":slots,"count":len(results)}

def book_appointment(phone_number: str, doctor_id: int, appointment_slot_id: int, confirmed_phone: bool, confirmed_booking: bool, patient_name: str | None = None, relationship_to_booker: str | None = None, idempotency_key: str | None = None):
    if not patient_name:
        return {"success":False,"requires_patient":True,"message":"Identify and confirm the patient's name and relationship before booking."}
    with SessionLocal() as db:
        try: return {"success":True,"appointment":book(db,phone_number=phone_number,doctor_id=doctor_id,appointment_slot_id=appointment_slot_id,confirmed_phone=confirmed_phone,confirmed_booking=confirmed_booking,patient_name=patient_name,relationship_to_booker=relationship_to_booker,idempotency_key=idempotency_key)}
        except Exception as e: return {"success":False,"message":getattr(e,"detail","Booking could not be completed.")}

def cancel_appointment(phone_number: str, confirmed_phone: bool, confirmed_cancellation: bool, appointment_reference: str | None = None, appointment_id: int | None = None, patient_name: str | None = None):
    with SessionLocal() as db:
        try:
            if not confirmed_phone:
                return {"success":False,"message":"First repeat the caller's phone number and obtain their confirmation."}
            if not patient_name:
                return {"success":False,"requires_patient":True,"appointments":[],"message":"Ask which named patient the appointment is for, repeat the name and obtain confirmation. Do not list appointments for a shared phone number."}
            if not appointment_reference and not appointment_id:
                matches = appointments_for_phone(db, phone_number, patient_name)
                if not matches:
                    return {"success":True,"requires_selection":False,"appointments":[],"message":"No active appointments were found for that patient and contact number."}
                return {"success":True,"requires_selection":True,"appointments":matches,"message":"Ask the caller which appointment they mean. Do not cancel until they confirm the exact appointment."}
            return cancel(db,phone_number=phone_number,confirmed_phone=True,confirmed_cancellation=confirmed_cancellation,appointment_reference=appointment_reference,appointment_id=appointment_id,patient_name=patient_name)
        except Exception as e: return {"success":False,"message":getattr(e,"detail","Cancellation could not be completed.")}
