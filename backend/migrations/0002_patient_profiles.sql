-- Additive migration: supports several named patients per contact number.
-- Existing appointment rows and data are intentionally left untouched.
CREATE TABLE IF NOT EXISTS patient_profiles (
    id INTEGER PRIMARY KEY,
    contact_phone_number VARCHAR(20) NOT NULL,
    patient_name VARCHAR(120) NOT NULL,
    name_key VARCHAR(120) NOT NULL,
    created_at DATETIME NOT NULL,
    CONSTRAINT uq_patient_contact_name UNIQUE (contact_phone_number, name_key)
);
CREATE INDEX IF NOT EXISTS ix_patient_profiles_contact_phone_number
    ON patient_profiles (contact_phone_number);

CREATE TABLE IF NOT EXISTS appointment_patient_links (
    appointment_id INTEGER PRIMARY KEY REFERENCES appointments(id) ON DELETE CASCADE,
    patient_profile_id INTEGER NOT NULL REFERENCES patient_profiles(id),
    relationship_to_booker VARCHAR(30)
);
CREATE INDEX IF NOT EXISTS ix_appointment_patient_links_patient_profile_id
    ON appointment_patient_links (patient_profile_id);
