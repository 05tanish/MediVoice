from datetime import datetime, time, timedelta
from .database import Base, SessionLocal, engine
from .models import Doctor, AppointmentSlot
from .conversation_state import clinic_today
from .services import clinic_closed

DOCTORS = [
 ("Dr. Meera Sharma", "Cardiology", "DM Cardiology, MD Medicine", 14, 900, "Preventive and interventional cardiology."),
 ("Dr. Arjun Nair", "Dermatology", "MD Dermatology, MBBS", 11, 700, "Medical and cosmetic dermatology."),
 ("Dr. Kavita Rao", "Neurology", "DM Neurology, MD Medicine", 16, 1000, "Adult neurology and headache care."),
 ("Dr. Rohan Malhotra", "Orthopedics", "MS Orthopedics, MBBS", 12, 800, "Joint, sports injury and spine care."),
 ("Dr. Ananya Iyer", "Pediatrics", "MD Pediatrics, MBBS", 9, 600, "Child health and preventive care."),
 ("Dr. Vikram Desai", "General Medicine", "MD Internal Medicine", 18, 500, "Primary care and chronic condition reviews."),
]

def seed():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.query(Doctor).count(): return
        for name, speciality, qualification, experience, fee, description in DOCTORS:
            doctor = Doctor(name=name, speciality=speciality, qualification=qualification, experience=experience, consultation_fee=fee, description=description)
            db.add(doctor); db.flush()
            for day in range(1, 9):
                d = clinic_today() + timedelta(days=day)
                if clinic_closed(d):
                    continue
                for hour, minute in [(9, 0), (10, 30), (14, 0), (15, 30)]:
                    start = time(hour, minute)
                    end = (datetime.combine(d, start) + timedelta(minutes=60)).time()
                    db.add(AppointmentSlot(doctor_id=doctor.id, date=d, start_time=start, end_time=end))
        db.commit()

if __name__ == "__main__": seed()
