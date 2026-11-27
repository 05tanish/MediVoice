-- Additive migration. Safe to apply to an existing demo database; no records
-- are dropped or rewritten. SQLAlchemy metadata creates this table on startup.
CREATE TABLE IF NOT EXISTS booking_operations (
    idempotency_key VARCHAR(120) PRIMARY KEY,
    appointment_id INTEGER NOT NULL UNIQUE REFERENCES appointments(id),
    created_at DATETIME NOT NULL
);
