"""Ephemeral per-call confirmation guard for voice tool execution.

The LLM can suggest arguments, but it cannot assert caller confirmation. This
state is owned by one Pipecat bot task and is discarded when that task ends.
"""
from __future__ import annotations

import re
import secrets
import unicodedata
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

import phonenumbers

CLINIC_TIMEZONE = os.getenv("CLINIC_TIMEZONE", "Asia/Kolkata")
INDIA_TZ = ZoneInfo(CLINIC_TIMEZONE)
_DIGITS = {
    "zero": "0", "oh": "0", "shunya": "0", "shoonya": "0", "sifar": "0", "शून्य": "0", "शुन्य": "0", "सिफर": "0", "सिफ़र": "0",
    "one": "1", "ek": "1", "एक": "1",
    "two": "2", "do": "2", "दो": "2",
    "three": "3", "teen": "3", "तीन": "3",
    "four": "4", "chaar": "4", "char": "4", "चार": "4",
    "five": "5", "paanch": "5", "panch": "5", "पांच": "5", "पाँच": "5",
    "six": "6", "chhe": "6", "chhah": "6", "छह": "6", "छः": "6",
    "seven": "7", "saat": "7", "सात": "7",
    "eight": "8", "aath": "8", "आठ": "8",
    "nine": "9", "nau": "9", "नौ": "9",
}
_TOKEN = re.compile(r"\+?\d+|[A-Za-z]+|[\u0900-\u097F]+", re.UNICODE)
_YES = {"yes", "yeah", "yep", "correct", "right", "haan", "han", "ha", "ji", "bilkul", "sahi", "हाँ", "हां", "जी", "सही", "ठीक"}
_NO = {"no", "nope", "wrong", "nahi", "nahin", "नहीं", "नही", "मत"}
_HESITATION = {"but", "lekin", "par", "wait", "maybe", "actually", "instead", "different", "change", "tomorrow", "kal", "parso", "aaj", "hold", "stop", "ruko", "रुको", "रहने", "लेकिन", "पर", "कल", "आज", "परसों", "मत"}


def clinic_today() -> date:
    return datetime.now(INDIA_TZ).date()


def parse_clinic_date(value: str, today: date | None = None) -> date | None:
    """Resolve clear English/Hinglish relative dates; return None if unclear."""
    base = today or clinic_today()
    text = re.sub(r"\s+", " ", value.strip().casefold())
    text = text.removeprefix("on ").removeprefix("for ")
    text = re.sub(r"\b(morning|afternoon|evening|night|subah|dopahar|shaam|sham|raat|सुबह|दोपहर|शाम|रात)\b", " ", text)
    text = " ".join(text.split())
    if text in {"today", "aaj", "आज"}:
        return base
    if text in {"tomorrow", "kal", "कल"}:
        return date.fromordinal(base.toordinal() + 1)
    if text in {"day after tomorrow", "parso", "parson", "परसों", "परसो"}:
        return date.fromordinal(base.toordinal() + 2)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    # Numeric Indian dates without a year (or with ambiguous slash order) are
    # deliberately not guessed. Ask the caller to state the month in words.
    if re.fullmatch(r"\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?", text):
        parts = re.split(r"[/-]", text)
        if len(parts) < 3 or len(parts[2]) != 4:
            return None
        try:
            return date(int(parts[2]), int(parts[1]), int(parts[0]))
        except ValueError:
            return None
    months = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12}
    month_pattern = "|".join(sorted(months, key=len, reverse=True))
    month_match = re.search(rf"\b(\d{{1,2}})\s+({month_pattern})(?:\s+(\d{{4}}))?\b|\b({month_pattern})\s+(\d{{1,2}})(?:,?\s+(\d{{4}}))?\b", text)
    if month_match:
        if month_match.group(1):
            day_number, month_number, year_text = int(month_match.group(1)), months[month_match.group(2)], month_match.group(3)
        else:
            month_number, day_number, year_text = months[month_match.group(4)], int(month_match.group(5)), month_match.group(6)
        try:
            candidate = date(int(year_text) if year_text else base.year, month_number, day_number)
            if not year_text and candidate < base:
                return None
            return candidate
        except ValueError:
            return None
    weekdays = {
        "monday": 0, "mon": 0, "somvaar": 0, "somwar": 0, "सोमवार": 0,
        "tuesday": 1, "tue": 1, "tues": 1, "mangalwar": 1, "मंगलवार": 1,
        "wednesday": 2, "wed": 2, "budhwar": 2, "बुधवार": 2,
        "thursday": 3, "thu": 3, "thur": 3, "guruwar": 3, "गुरुवार": 3,
        "friday": 4, "fri": 4, "shukrawar": 4, "शुक्रवार": 4,
        "saturday": 5, "sat": 5, "shanivar": 5, "शनिवार": 5,
        "sunday": 6, "sun": 6, "ravivar": 6, "रविवार": 6,
    }
    for name, weekday in weekdays.items():
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text):
            delta = (weekday - base.weekday()) % 7
            if delta == 0 and ("next" in text or "agle" in text or "अगले" in text):
                delta = 7
            return date.fromordinal(base.toordinal() + delta)
    return None


def normalize_phone(value: str) -> str | None:
    """Convert written or spoken digit groups to canonical E.164; reject ambiguity."""
    tokens = _TOKEN.findall(value.casefold())
    groups: list[str] = []
    current = ""
    for token in tokens:
        bare = token.lstrip("+")
        if bare.isdigit():
            # Preserve a whole number transcription as one candidate; spoken
            # individual digits remain separate tokens and are concatenated.
            current += bare
        elif token in _DIGITS:
            current += _DIGITS[token]
        else:
            if current:
                groups.append(current)
                current = ""
    if current:
        groups.append(current)

    candidates = [g for g in groups if len(g) >= 10]
    if len(candidates) != 1:
        return None
    raw = candidates[0]
    # Accept exactly a 10 digit Indian mobile, +91/91 prefix, or the domestic
    # trunk zero. Other extra digits are not silently truncated.
    if len(raw) == 11 and raw.startswith("0"):
        raw = raw[1:]
    elif len(raw) == 12 and raw.startswith("91"):
        raw = raw[2:]
    if len(raw) != 10:
        return None
    try:
        parsed = phonenumbers.parse(raw, "IN")
        if not phonenumbers.is_valid_number(parsed):
            return None
        kind = phonenumbers.number_type(parsed)
        if kind not in (phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE):
            return None
        if phonenumbers.region_code_for_number(parsed) != "IN":
            return None
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        return None


def _affirmation(text: str) -> bool:
    words = set(_TOKEN.findall(text.casefold()))
    if words & (_NO | _HESITATION):
        return False
    if words & _YES:
        return True
    lower = text.casefold()
    # Clear action requests can serve as explicit consent when the assistant
    # has just repeated the specific booking/cancellation details.
    return bool(re.search(r"\b(book|cancel)\s+(this|it|that|kar|कर|कर दीजिए|कर दीजिये|slot|the slot|that slot)", lower))


def _negation(text: str) -> bool:
    return bool(set(_TOKEN.findall(text.casefold())) & _NO)


def _contains_phone(text: str, expected: str) -> bool:
    for sentence in re.split(r"[.!?;\n]", text):
        if normalize_phone(sentence) == expected:
            return True
    return False


def patient_name_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value.casefold())
    return " ".join(re.sub(r"[^\w\u0900-\u097f]+", " ", normalized).split())


@dataclass
class VoiceCallState:
    session_nonce: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    active: bool = True
    pending_phone: str | None = None
    confirmed_phone: str | None = None
    phone_readback_seen: bool = False
    offered_slots: dict[int, dict] = field(default_factory=dict)
    pending_booking_slot: int | None = None
    confirmed_booking_slot: int | None = None
    pending_cancel_reference: str | None = None
    confirmed_cancel_reference: str | None = None
    offered_cancel_references: set[str] = field(default_factory=set)
    caller_buffer: str = ""
    patient_context_buffer: str = ""
    pending_patient_name: str | None = None
    confirmed_patient_name: str | None = None
    pending_patient_relationship: str | None = None
    confirmed_patient_relationship: str | None = None
    patient_readback_seen: bool = False
    assistant_buffer: str = ""

    def booking_key(self, slot_id: int) -> str:
        return f"voice:{self.session_nonce}:{slot_id}"

    def stage_patient_identity(self, patient_name: str, relationship: str) -> tuple[bool, str]:
        name = " ".join(patient_name.split())
        key = patient_name_key(name)
        if len(key) < 2 or len(name) > 120:
            return False, "Ask for the patient's name again; it must be clear before continuing."
        if not self.confirmed_phone:
            return False, "Confirm the contact number first, then ask who the appointment is for."
        if f" {key} " not in f" {patient_name_key(self.patient_context_buffer)} ":
            return False, "The patient name was not clearly spoken by the caller. Ask them to say the name before repeating it."
        allowed = {"self", "parent", "child", "spouse", "caregiver", "other"}
        if relationship not in allowed:
            return False, "Ask whether the appointment is for the caller or a family member, then choose the matching relationship."
        if relationship != "self":
            relation_terms = {
                "parent": {"parent", "mother", "mom", "mummy", "maa", "father", "dad", "papa", "pita", "pitaji", "माँ", "मम्मी", "पापा", "पिताजी"},
                "child": {"child", "son", "daughter", "beta", "beti", "baccha", "बेटा", "बेटी", "बच्चा"},
                "spouse": {"spouse", "wife", "husband", "partner", "patni", "pati", "पत्नी", "पति"},
                "caregiver": {"caregiver", "guardian", "देखभाल", "अभिभावक", "patient", "ward"},
                "other": {"relative", "family", "friend", "other", "rishtedaar", "parivaar", "रिश्तेदार", "परिवार"},
            }
            spoken_words = set(_TOKEN.findall(self.caller_buffer.casefold()))
            has_direct_term = bool(spoken_words.intersection(relation_terms[relationship]))
            # Allow inverted child phrasing when caller is identifying patient as their parent ("I am his son", "unka beta hoon")
            is_child_of_parent = relationship == "parent" and bool(
                re.search(r"\b(his son|her son|their son|his daughter|her daughter|their daughter|unka beta|unke bete|unki beti|beta hoon|bete hain|beti hoon)\b|(?:बेटा हूँ|बेटी हूँ|उनके बेटे|उनकी बेटी|बेटा हु)", self.caller_buffer.casefold())
            )
            if not has_direct_term and not is_child_of_parent:
                return False, "The caller did not clearly state that relationship. Ask how they are related to the patient."
        else:
            recent = patient_name_key(self.patient_context_buffer[-900:])
            self_reference = re.search(r"\b(for me|myself|i am the patient|i'm the patient|mere liye|apne liye|main patient)\b|(?:मेरे लिए|अपने लिए|मैं मरीज|मैं पेशेंट)", recent)
            if not self_reference:
                return False, "Do not assume the caller is the patient. Ask whether the appointment is for them or someone else."
        self.pending_patient_name = name
        self.confirmed_patient_name = None
        self.pending_patient_relationship = relationship
        self.confirmed_patient_relationship = None
        self.patient_readback_seen = False
        self.assistant_buffer = ""
        return True, "Repeat the patient name and relationship, ask if both are correct, and wait for a clear yes or correction."

    def observe_caller(self, text: str) -> None:
        if not self.active:
            return
        self.caller_buffer = (self.caller_buffer + " " + text)[-3000:]
        number = normalize_phone(text)
        if number:
            if number != self.confirmed_phone and number != self.pending_phone:
                self.confirmed_phone = None
                self.pending_phone = number
                self.phone_readback_seen = False
                self.confirmed_booking_slot = None
                self.pending_booking_slot = None
                self.confirmed_cancel_reference = None
                self.pending_cancel_reference = None
                self.confirmed_patient_name = None
                self.pending_patient_name = None
                self.confirmed_patient_relationship = None
                self.pending_patient_relationship = None
                self.patient_readback_seen = False
                self.assistant_buffer = ""
                self.patient_context_buffer = text[-1800:]
                return
            self.patient_context_buffer = (self.patient_context_buffer + " " + text)[-1800:]
            if self.pending_phone and number == self.pending_phone and self.phone_readback_seen and _affirmation(text):
                self.confirmed_phone = self.pending_phone
                self.pending_phone = None
                self.phone_readback_seen = False
            return
        self.patient_context_buffer = (self.patient_context_buffer + " " + text)[-1800:]
        tokens = set(_TOKEN.findall(text.casefold()))
        number_cues = {"number", "phone", "mobile", "नंबर", "फोन", "मोबाइल", "फ़ोन"}
        change_cues = {"change", "different", "wrong", "galat", "actually", "instead", "new", "naya", "dusra", "badal", "गलत", "बदल", "दूसरा", "नया"}
        has_digits = any(t.lstrip("+").isdigit() or t in _DIGITS for t in tokens)
        if (tokens & number_cues) and not _affirmation(text) and (
            _negation(text) or bool(tokens & change_cues) or has_digits or not self.confirmed_phone
        ):
            self.confirmed_phone = None
            self.pending_phone = None
            self.phone_readback_seen = False
            self.confirmed_booking_slot = None
            self.confirmed_cancel_reference = None
            self.confirmed_patient_name = None
            self.pending_patient_name = None
            self.confirmed_patient_relationship = None
            self.pending_patient_relationship = None
            self.patient_readback_seen = False
            return
        if self.pending_phone and self.phone_readback_seen:
            if _affirmation(text):
                self.confirmed_phone = self.pending_phone
                self.pending_phone = None
                self.phone_readback_seen = False
            elif _negation(text):
                self.pending_phone = None
                self.phone_readback_seen = False
                self.confirmed_phone = None
        if self.pending_booking_slot is not None:
            if _affirmation(text):
                self.confirmed_booking_slot = self.pending_booking_slot
            elif _negation(text):
                self.confirmed_booking_slot = None
            self.pending_booking_slot = None
        if self.pending_cancel_reference:
            if _affirmation(text):
                self.confirmed_cancel_reference = self.pending_cancel_reference
            elif _negation(text):
                self.confirmed_cancel_reference = None
            self.pending_cancel_reference = None
        if self.pending_patient_name and self.patient_readback_seen:
            if _affirmation(text):
                self.confirmed_patient_name = self.pending_patient_name
                self.confirmed_patient_relationship = self.pending_patient_relationship
            elif _negation(text):
                self.confirmed_patient_name = None
                self.confirmed_patient_relationship = None
                self.patient_context_buffer = ""
            self.pending_patient_name = None
            self.pending_patient_relationship = None
            self.patient_readback_seen = False
            if self.confirmed_patient_name:
                self.patient_context_buffer = ""

    def observe_assistant(self, text: str) -> None:
        if not self.active:
            return
        self.assistant_buffer = (self.assistant_buffer + " " + text)[-1200:]
        lower = self.assistant_buffer.casefold()
        normalized_words = " ".join(_TOKEN.findall(lower))
        if self.pending_patient_name:
            name_key = patient_name_key(self.pending_patient_name)
            assistant_key = patient_name_key(self.assistant_buffer)
            asks_confirmation = "?" in self.assistant_buffer or any(phrase in lower for phrase in ("is that correct", "sahi hai", "right?", "ठीक है"))
            relationship_phrases = {
                "self": ("for you", "for yourself", "aapke liye", "aapka appointment", "आपके लिए"),
                "parent": ("your parent", "your mother", "your father", "your mum", "your dad", "aapke papa", "aapki mummy", "आपके पिता", "आपके पापा", "आपकी माँ", "आपकी मम्मी", "his son", "her son", "his daughter", "her daughter", "unke bete", "unki beti", "उनके बेटे", "उनकी बेटी", "unke pita", "unki mata"),
                "child": ("your child", "your son", "your daughter", "aapke bete", "aapki beti", "आपके बेटे", "आपका बेटा", "आपकी बेटी", "you are the parent", "you are the father", "you are the mother"),
                "spouse": ("your wife", "your husband", "your spouse", "aapki wife", "aapke husband", "आपकी पत्नी", "आपके पति"),
                "caregiver": ("your ward", "person you care for", "aapke patient", "आपके मरीज"),
                "other": ("your relative", "your family member", "aapke rishtedaar", "आपके रिश्तेदार"),
            }
            relation_repeated = any(phrase in lower for phrase in relationship_phrases.get(self.pending_patient_relationship or "", ()))
            if name_key and f" {name_key} " in f" {assistant_key} " and relation_repeated and asks_confirmation:
                self.patient_readback_seen = True
        if self.pending_phone and _contains_phone(self.assistant_buffer, self.pending_phone):
            self.phone_readback_seen = True
        asks_to_book = any(phrase in lower for phrase in ("book this", "book it", "shall i book", "like me to book", "book kar", "book कर", "बुक कर", "book karoon", "book karun", "appointment confirm", "confirm this appointment", "proceed with booking", "book that slot", "book the slot", "book slot"))
        if asks_to_book:
            for slot_id, slot in self.offered_slots.items():
                doctor_name = str(slot.get("doctor_name", "")).casefold()
                time_text = str(slot.get("start_time", ""))
                date_text = str(slot.get("date", ""))
                date_label = ""
                weekday_label = ""
                short_date_label = ""
                hindi_date_label = ""
                try:
                    offered_date = date.fromisoformat(date_text)
                    date_label = f"{offered_date.strftime('%A %d %B').replace(' 0', ' ')}".casefold()
                    short_date_label = f"{offered_date.strftime('%d %B')}".casefold()
                    weekday_label = offered_date.strftime('%A').casefold()
                    hindi_weekdays = ("सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार")
                    hindi_months = ("", "जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर")
                    hindi_date_label = f"{hindi_weekdays[offered_date.weekday()]} {offered_date.day} {hindi_months[offered_date.month]}"
                except ValueError:
                    pass
                has_time = False
                if time_text:
                    try:
                        slot_hour, slot_minute = (int(part) for part in time_text.split(":"))
                        from datetime import time as clock_time
                        spoken_time = clock_time(slot_hour, slot_minute).strftime("%I:%M %p").lstrip("0").casefold()
                        short_time = clock_time(slot_hour, slot_minute).strftime("%I %p").lstrip("0").casefold() if slot_minute == 0 else ""
                        has_time = any(value in lower for value in (time_text, spoken_time, short_time) if value)
                    except ValueError:
                        pass
                has_date = bool(
                    date_text and (
                        date_text in lower
                        or " ".join(_TOKEN.findall(date_label)) in normalized_words
                        or " ".join(_TOKEN.findall(short_date_label)) in normalized_words
                        or " ".join(_TOKEN.findall(hindi_date_label)) in normalized_words
                        or (weekday_label and weekday_label in lower)
                    )
                ) or len(self.offered_slots) == 1
                doc_last_name = doctor_name.split()[-1] if doctor_name else ""
                has_doc = (doctor_name and doctor_name in lower) or (doc_last_name and len(doc_last_name) > 3 and doc_last_name in lower) or ("doctor" in lower and len(self.offered_slots) == 1)
                has_phone = bool(self.confirmed_phone or (self.pending_phone and _contains_phone(self.assistant_buffer, self.pending_phone)))
                if (has_doc or len(self.offered_slots) == 1) and has_time and has_date and has_phone:
                    self.pending_booking_slot = slot_id

        asks_to_cancel = any(phrase in lower for phrase in ("cancel this", "cancel it", "shall i cancel", "like me to cancel", "cancel kar", "cancel कर", "cancel karoon", "cancel karun"))
        if asks_to_cancel:
            ref = re.search(r"\bNX-[A-F0-9]{8}\b", self.assistant_buffer, re.IGNORECASE)
            if ref and ref.group(0).upper() in self.offered_cancel_references:
                self.pending_cancel_reference = ref.group(0).upper()

    def close(self) -> None:
        self.active = False
        self.pending_phone = self.confirmed_phone = None
        self.offered_slots.clear()
        self.pending_booking_slot = self.confirmed_booking_slot = None
        self.pending_cancel_reference = self.confirmed_cancel_reference = None
        self.offered_cancel_references.clear()
        self.caller_buffer = ""
        self.patient_context_buffer = ""
        self.pending_patient_name = self.confirmed_patient_name = None
        self.pending_patient_relationship = self.confirmed_patient_relationship = None
        self.patient_readback_seen = False
        self.assistant_buffer = ""
