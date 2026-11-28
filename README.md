# MediVoice Clinic · Voice appointment assistant

A browser-based virtual receptionist and clinic control center. Patients can talk naturally to an AI receptionist to find doctors, check real appointment slots, book visits, or cancel their own appointments. The dashboard is backed by the same SQLite data used by the voice tools.

> Demo only. Seeded doctors and patient records are fictional. Do not use this application with real patient data or for medical care.

## Features

- React, TypeScript, Vite, Tailwind and Lucide dashboard with live API data, responsive doctor directory, appointments and clinic counts.
- Phone-style call window with microphone access, mute/end controls, call status, elapsed timer, transcript and live microphone level visualization.
- Python FastAPI API and SQLAlchemy SQLite persistence, seeded with six fictional doctors across six specialities and eight days of appointment slots.
- Voice pipeline built with Pipecat SmallWebRTC, ElevenLabs STT/TTS, Gemini, and Silero VAD.
- Three backend-backed tools: `check_doctor_availability`, `book_appointment`, and `cancel_appointment`.
- Explicit phone and action confirmations are checked by the business service; slot claim is atomic and duplicate appointments are constrained in SQLite.
- India-first safety helpers normalize common spoken English/Hindi digits, resolve a conservative set of relative dates in `Asia/Kolkata`, map common doctor descriptions, and keep caller confirmation state server-side per active voice task.
- Booking retries support an optional `Idempotency-Key`; confirmed voice bookings persist an operation key so transport retries do not create another appointment.
- Sundays are closed by default; clinic-specific closure dates can be configured and blocked slots support doctor leave or temporary closures.

## Architecture

```mermaid
flowchart LR
  Browser[React dashboard and mic] <-->|SmallWebRTC audio and RTVI events| Pipecat[Pipecat runner]
  Pipecat --> STT[ElevenLabs STT]
  STT --> Gemini[Gemini LLM and function calling]
  Gemini --> Tools[Availability / book / cancel tools]
  Tools --> Service[Shared booking business logic]
  Service --> DB[(SQLite)]
  Gemini --> TTS[ElevenLabs TTS]
  TTS --> Browser
  Browser <-->|REST and refresh| API[FastAPI]
  API --> Service
```

The REST API runs on port 8000. Pipecat's SmallWebRTC runner runs separately on 7860 and owns the `/api/offer` signaling endpoint. This follows Pipecat's current self-hosted browser transport guidance; the client and server use matching SmallWebRTC transports. SmallWebRTC is intended here for local demos and self-hosting, and cross-network deployment may need STUN/TURN configuration. See [Pipecat transport selection](https://docs.pipecat.ai/client/concepts/choosing-a-transport) and [Small WebRTC transport](https://docs.pipecat.ai/api-reference/server/services/transport/small-webrtc).

## Requirements and setup

- Python 3.11+
- Node.js 20+
- Gemini or Groq API key, plus an ElevenLabs API key, for live voice calls

At repository root:

```sh
cp .env.example .env
# Set GEMINI_API_KEY (or GROQ_API_KEY) and ELEVENLABS_API_KEY in .env
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m app.seed
python -m app.main
```

In a second terminal:

```sh
cd backend
source .venv/bin/activate
python -m app.voice -t webrtc --allowed-origins http://localhost:5173
```

In a third terminal:

```sh
cd frontend
npm install
npm run dev
```

Visit <http://localhost:5173>. FastAPI docs are at <http://localhost:8000/docs>. Microphone access works on localhost; a deployed site must use HTTPS. Vite's default API/voice URLs point to local ports. Override with `VITE_API_URL` and `VITE_VOICE_URL` at frontend build time if needed.

## Environment

`.env.example` lists all supported backend variables. Run backend commands from `backend/` so the default `sqlite:///./medivoice.db` is created there. The API seeds the database on startup, and `python -m app.seed` can also be run safely; existing doctors prevent duplicate seeding. No API secrets are sent to the browser.

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Gemini model access (required for calls) |
| `GROQ_API_KEY` | Uses Groq for voice calls when configured; otherwise Gemini is used |
| `ELEVENLABS_API_KEY` | ElevenLabs STT and TTS (required for calls) |
| `GEMINI_MODEL` | Defaults to `gemini-3.8-flash` |
| `GEMINI_FALLBACK_MODEL` | Defaults to `gemini-3.6-flash` for transient primary-model overload |
| `GROQ_MODEL` | Defaults to `openai/gpt-oss-20b` when `GROQ_API_KEY` is configured |
| `ELEVENLABS_STT_MODEL` | Defaults to `scribe_v2` |
| `ELEVENLABS_TTS_MODEL` | Defaults to `eleven_turbo_v2_5` |
| `ELEVENLABS_VOICE_ID` | Defaults to a public ElevenLabs voice ID; replace with an enabled voice |
| `DATABASE_URL` | SQLAlchemy URL, defaults to local SQLite |
| `BACKEND_HOST`, `BACKEND_PORT` | REST bind host and port |
| `VOICE_HOST`, `VOICE_PORT` | Pipecat runner bind host and port |
| `CORS_ORIGINS` | Comma-separated frontend origins |
| `FRONTEND_URL` | Frontend origin for deployment configuration |
| `CLOSED_WEEKDAYS` | Optional comma-separated Python weekdays (`0` Monday … `6` Sunday); empty means no weekly closure is assumed |
| `CLINIC_CLOSED_DATES` | Optional comma-separated clinic dates in `YYYY-MM-DD` format |
| `CLINIC_TIMEZONE` | Schedule timezone; defaults to `Asia/Kolkata` |
| `LOG_LEVEL` | Voice runner logging level; defaults to `INFO` to keep transcript content out of debug logs |

## API

- `GET /api/health`
- `GET /api/doctors`, `GET /api/doctors/{doctor_id}`
- `GET /api/availability?speciality=Cardiology&date=YYYY-MM-DD`
- `GET /api/doctors/{doctor_id}/availability`
- `GET /api/appointments?limit=50&offset=0` (phone masked)
- `GET /api/appointments/{appointment_id}`
- `POST /api/appointments` (requires `phone_number`, `doctor_id`, `appointment_slot_id`, `confirmed_phone`, and `confirmed_booking`; accepts optional `Idempotency-Key` header)
- `POST /api/appointments/{appointment_id}/cancel` (requires spoken number and `confirmed_cancellation`)
- `GET /api/dashboard/stats`

FastAPI validates request shape; domain services validate Indian mobile numbers, confirmation flags, active slot state and appointment ownership. The voice tools call these same domain services. In voice calls, tool confirmation flags from Gemini are ignored: a per-call server guard observes the transcribed phone number, assistant readback, caller yes/no, offered slots and final spoken slot confirmation. Booking atomically changes the available slot and stores an idempotency record when a key is supplied. SQLite is the database currently configured in this checkout; no PostgreSQL deployment or migration is configured.

## Voice, booking, and cancellation

Browser microphone audio travels over Pipecat SmallWebRTC. ElevenLabs transcribes it; Gemini handles the receptionist conversation and invokes typed server-side tools; ElevenLabs generates speech for browser playback. Pipecat emits transcript and function activity to the live call panel. Availability is queried from SQLite. The prompt supports English, Hindi and Hinglish and common Indian doctor descriptions. To book, the server observes the caller's number, verifies that the receptionist read it back and the caller agreed, then requires the selected slot to have been offered and repeated with date/time/number before accepting the final yes. Cancellation has a safe preview step and requires the caller's own confirmed number, a spoken reference readback, and yes. Provider pronunciation quality and real accent handling still require human testing.

## Testing

Run from `backend/` after installing dependencies:

```sh
pytest -q
```

Tests cover API health and seed records, confirmation requirements, duplicate slot booking, cancellation ownership and preview, cancellation success, spoken Indian number parsing, correction/rejection, clinic-local date interpretation, speciality aliases, idempotent booking retries, and masked appointment details. Voice provider calls are not exercised by unit tests; live conversation verification requires valid keys and microphone permission. See `docs/edge-case-test-report.md` for the tested matrix and limitations.

## Limitations and next steps

- One contact number may be associated with separately named patients. The caller must identify and confirm the patient; this is not identity verification.
- Exact-time seeded slots only. Walk-ins, offline receptionist bookings, queue tokens, branches, OPD categories, notifications and payments are not synchronized or represented.
- This is an assignment demo, not a compliant clinical or patient-record system.
- SmallWebRTC may require STUN/TURN when client and server are on different networks. For a globally distributed production service, evaluate a managed WebRTC transport.
- SQLite is suitable for this local demo; production multi-instance deployments should use managed PostgreSQL and migrations.
- A persistent call audit log and authenticated clinic administration are not implemented. Caller identity is intentionally based only on the number spoken during each call, per assignment requirements.
- The number confirmation guard is per active voice process and is not identity verification suitable for real records. Appointments persist independently if a call drops. The API itself is a demo API and should not be exposed publicly without authentication and rate limiting.
- The DPDP Act, 2023 and DPDP Rules, 2025 have notified phased commencement; this demo is not a legal compliance assessment. Review current MeitY notifications and rules with qualified counsel before processing real personal data.
- English/Hinglish/Hindi prompts and text normalization are implemented, but regional accent/noise testing has not been performed. Broad Hindi date phrases, rescheduling, holiday UI, public-holiday data, live call reconnection and transcript persistence are not implemented.
- This demo intentionally remains on the SQLite database already configured in the repository. PostgreSQL is not configured here; use the documented migration and a reviewed database migration plan before changing the live database engine.
- Automated browser E2E and real provider integration tests require installed browser tooling and live credentials.

## Submission files

- `docs/pipeline-description.md` — short honest pipeline explanation.
- `docs/demo-script.md` — recording sequence under three minutes.
- `docs/india-edge-cases.md` — India-first behavior and unsupported cases.
- `docs/edge-case-test-report.md` — actual automated checks and unverified voice scenarios.
- `docs/architecture.md` — current transport, session guard, persistence, and database design.
- `backend/app/` — API, models, shared services, seed data, tools, Pipecat agent.
- `frontend/src/` — responsive dashboard and call experience.
