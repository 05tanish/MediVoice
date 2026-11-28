import os, logging
from contextlib import asynccontextmanager
from datetime import date
from fastapi import FastAPI, Depends, HTTPException, Query, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from .database import Base, engine, get_db
from .models import Doctor, Appointment, AppointmentSlot
from .services import DomainError, available_slots, book, cancel, appointment_dict
from .conversation_state import clinic_today
from .seed import seed

logging.basicConfig(level=logging.INFO)
@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    seed()
    yield

app = FastAPI(title="MediVoice Clinic API", version="1.0.0", description="Appointment API and data services for the MediVoice voice receptionist.", lifespan=lifespan)
origins = [o.strip() for o in (os.getenv("CORS_ORIGINS") or os.getenv("FRONTEND_URL") or "http://localhost:5173").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False, allow_methods=["GET", "POST"], allow_headers=["*"])

class BookingInput(BaseModel):
    phone_number: str
    doctor_id: int
    appointment_slot_id: int
    confirmed_phone: bool
    confirmed_booking: bool
    patient_name: str | None = None
class CancelInput(BaseModel):
    phone_number: str
    patient_name: str = Field(min_length=2, max_length=120)
    confirmed_phone: bool
    confirmed_cancellation: bool

def execute_domain(fn):
    try: return fn()
    except DomainError as e: raise HTTPException(e.status, e.detail)

@app.get("/api/health")
def health(): return {"status":"ok", "service":"medivoice-clinic-api", "voice_ready":bool((os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY")) and os.getenv("ELEVENLABS_API_KEY"))}

@app.get("/api/doctors")
def doctors(db: Session = Depends(get_db)):
    rows = db.scalars(select(Doctor).where(Doctor.active.is_(True)).order_by(Doctor.speciality, Doctor.name)).all()
    return [{"id":d.id,"name":d.name,"speciality":d.speciality,"qualification":d.qualification,"experience":d.experience,"consultation_fee":d.consultation_fee,"description":d.description,"active":d.active} for d in rows]

@app.get("/api/doctors/{doctor_id}")
def doctor_detail(doctor_id: int, db: Session = Depends(get_db)):
    d = db.get(Doctor, doctor_id)
    if not d or not d.active: raise HTTPException(404, "Doctor not found")
    return {"id":d.id,"name":d.name,"speciality":d.speciality,"qualification":d.qualification,"experience":d.experience,"consultation_fee":d.consultation_fee,"description":d.description,"active":d.active}

def serialize_slot(slot, doctor):
    return {"id":slot.id,"doctor_id":doctor.id,"doctor_name":doctor.name,"speciality":doctor.speciality,"consultation_fee":doctor.consultation_fee,"date":slot.date.isoformat(),"start_time":slot.start_time.strftime("%H:%M"),"end_time":slot.end_time.strftime("%H:%M"),"status":slot.status}

@app.get("/api/availability")
def availability(doctor_id: int | None = None, doctor_name: str | None = None, speciality: str | None = None, on_date: date | None = Query(None, alias="date"), db: Session = Depends(get_db)):
    return [serialize_slot(s,d) for s,d in available_slots(db, doctor_id, speciality, doctor_name, on_date)]

@app.get("/api/doctors/{doctor_id}/availability")
def doctor_availability(doctor_id: int, on_date: date | None = Query(None, alias="date"), db: Session = Depends(get_db)):
    return availability(doctor_id=doctor_id, on_date=on_date, db=db)

@app.get("/api/appointments")
def appointments(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), db: Session = Depends(get_db)):
    rows = db.scalars(select(Appointment).order_by(Appointment.appointment_date.desc(), Appointment.start_time).limit(limit).offset(offset)).all()
    return [appointment_dict(db,a, reveal_phone=False) for a in rows]

@app.get("/api/appointments/{appointment_id}")
def appointment_detail(appointment_id: int, db: Session = Depends(get_db)):
    a = db.get(Appointment, appointment_id)
    if not a: raise HTTPException(404,"Appointment not found")
    return appointment_dict(db,a,reveal_phone=False)

@app.post("/api/appointments", status_code=201)
def create_appointment(payload: BookingInput, db: Session = Depends(get_db), idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120)):
    return execute_domain(lambda: book(db, **payload.model_dump(), idempotency_key=idempotency_key))

@app.post("/api/appointments/{appointment_id}/cancel")
def cancel_appointment(appointment_id: int, payload: CancelInput, db: Session = Depends(get_db)):
    return execute_domain(lambda: cancel(db, appointment_id=appointment_id, **payload.model_dump()))

@app.get("/api/dashboard/stats")
def dashboard_stats(db: Session = Depends(get_db)):
    today = clinic_today()
    return {"total_appointments":db.scalar(select(func.count()).select_from(Appointment)),"today_appointments":db.scalar(select(func.count()).select_from(Appointment).where(Appointment.appointment_date==today, Appointment.status=="confirmed")),"available_doctors":db.scalar(select(func.count()).select_from(Doctor).where(Doctor.active.is_(True))),"available_slots":len(available_slots(db)),"confirmed_appointments":db.scalar(select(func.count()).select_from(Appointment).where(Appointment.status=="confirmed")),"cancelled_appointments":db.scalar(select(func.count()).select_from(Appointment).where(Appointment.status=="cancelled"))}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=os.getenv("BACKEND_HOST", "0.0.0.0"), port=int(os.getenv("BACKEND_PORT", "8000")), reload=True)
