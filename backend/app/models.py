from datetime import date, datetime, time, timezone
from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Time, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .database import Base

def now_utc(): return datetime.now(timezone.utc)

class Doctor(Base):
    __tablename__ = "doctors"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    speciality: Mapped[str] = mapped_column(String(80), index=True)
    qualification: Mapped[str] = mapped_column(String(160))
    experience: Mapped[int] = mapped_column(Integer)
    consultation_fee: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(300), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    slots: Mapped[list["AppointmentSlot"]] = relationship(back_populates="doctor")


class PatientProfile(Base):
    """A named patient under a contact number; the caller is not assumed to be them."""
    __tablename__ = "patient_profiles"
    __table_args__ = (UniqueConstraint("contact_phone_number", "name_key", name="uq_patient_contact_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    contact_phone_number: Mapped[str] = mapped_column(String(20), index=True)
    patient_name: Mapped[str] = mapped_column(String(120))
    name_key: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AppointmentPatientLink(Base):
    """Per-appointment patient association and optional caller relationship."""
    __tablename__ = "appointment_patient_links"
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id", ondelete="CASCADE"), primary_key=True)
    patient_profile_id: Mapped[int] = mapped_column(ForeignKey("patient_profiles.id"), index=True)
    relationship_to_booker: Mapped[str | None] = mapped_column(String(30), nullable=True)

class AppointmentSlot(Base):
    __tablename__ = "appointment_slots"
    __table_args__ = (UniqueConstraint("doctor_id", "date", "start_time", name="uq_doctor_slot"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"), index=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    status: Mapped[str] = mapped_column(String(20), default="available", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    doctor: Mapped[Doctor] = relationship(back_populates="slots")

class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (Index("uq_active_appointment_slot", "slot_id", unique=True, sqlite_where=text("status = 'confirmed'"), postgresql_where=text("status = 'confirmed'")),)
    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_reference: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    patient_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    phone_number: Mapped[str] = mapped_column(String(20), index=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("appointment_slots.id"))
    appointment_date: Mapped[date] = mapped_column(Date)
    start_time: Mapped[time] = mapped_column(Time)
    status: Mapped[str] = mapped_column(String(20), default="confirmed", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)


class BookingOperation(Base):
    """Persistent idempotency record for safe booking retries."""
    __tablename__ = "booking_operations"
    idempotency_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
