"""Pipecat SmallWebRTC voice agent; API credentials remain server-side."""
import os, sys, logging, asyncio, aiohttp
from loguru import logger as pipecat_logger
from google.genai.types import HttpOptions, HttpRetryOptions
from pipecat.runner.types import RunnerArguments
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask, PipelineParams
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams, LLMAssistantAggregatorParams, LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor, FrameDirection
from pipecat.frames.frames import TextFrame, TranscriptionFrame
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.services.elevenlabs.stt import ElevenLabsSTTService
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.groq.llm import GroqLLMService
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.services.llm_service import FunctionCallParams
from pipecat.frames.frames import LLMRunFrame
from .tools import check_doctor_availability as query_availability, book_appointment as create_booking, cancel_appointment as perform_cancellation
from .conversation_state import VoiceCallState, normalize_phone, patient_name_key, clinic_today

log = logging.getLogger("medivoice.voice")
logging.getLogger("pipecat").setLevel(logging.INFO)
pipecat_logger.remove()
pipecat_logger.add(sys.stderr, level="INFO")  # Provider debug logs can contain caller transcripts and identifiers.


class ResilientGeminiService(GoogleLLMService):
    """Switch once to a configured stable Gemini model if the primary is temporarily unavailable."""

    TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}

    def __init__(self, *args, fallback_model: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fallback_model = fallback_model
        self.fallback_active = False

    async def _stream_response(self, context):
        emitted_chunk = False
        try:
            async for chunk in super()._stream_response(context):
                emitted_chunk = True
                yield chunk
        except Exception as error:
            code = getattr(error, "code", None) or getattr(error, "status_code", None)
            response = getattr(error, "response", None)
            code = code or getattr(response, "status_code", None)
            if (
                emitted_chunk
                or self.fallback_active
                or not self.fallback_model
                or self.fallback_model == getattr(self._settings, "model", None)
                or code not in self.TRANSIENT_STATUS_CODES
            ):
                raise
            log.warning("Gemini primary model temporarily unavailable; switching this call to the configured fallback model")
            await self._update_settings(GoogleLLMService.Settings(model=self.fallback_model))
            self.fallback_active = True
            async for chunk in super()._stream_response(context):
                yield chunk


SYSTEM = """You are the warm, patient AI appointment assistant for fictional MediVoice Clinic in India. You are not a human receptionist or a doctor. Speak naturally and briefly in the caller's current language (English, Hindi or Hinglish); preserve context when language changes. If unclear, ask just about the uncertain detail rather than guessing. Ask one question at a time and never shame someone for repeating information.

When the call first connects, greet the caller once with: "Hello, welcome to MediVoice Clinic. I'm your AI appointment assistant. How can I help you today?" Do not repeat this opening greeting during an ongoing conversation.

Whenever the caller asks about doctors, specialities, or availability (e.g. cardiology, skin, child, etc.), IMMEDIATELY call check_doctor_availability to query real slots. Do NOT delay or ask for the patient's name or phone before checking doctor availability.
If the requested date or time has passed, is closed (Sundays are closed), or has no slots, immediately check the next available open day (e.g. Monday) and proactively suggest those specific available times to the caller.

When the caller chooses or wants to book an available slot:
1. Confirm who the patient is (their full name and relationship to the caller). The caller and patient may be different (e.g., son booking for father, parent for child). Call confirm_patient_identity with patient_name and relationship_to_booker ('self', 'parent', 'child', 'spouse', 'caregiver', 'other') only after caller states them. Repeat the name and relationship to get explicit yes.
2. Confirm the 10-digit Indian contact phone number (ask once if not already confirmed; read it back and get explicit confirmation).
3. Once patient and phone are confirmed, repeat the chosen appointment details (doctor, date, time) and ask a clear yes/no question to book. When the caller confirms with yes, immediately call book_appointment.

Understand common everyday doctor descriptions (heart doctor=Cardiology, skin specialist=Dermatology, bone specialist=Orthopedics, child specialist=Pediatrics, brain specialist=Neurology, family/general doctor=General Medicine); clarify ambiguous descriptions and use only real directory results. Never diagnose or prescribe. For possible emergencies, stop routine booking and calmly advise immediate emergency help; in India call 112. Never say emergency services were contacted.
For cancellation, first confirm which named patient the caller means, list only that patient's matching appointments, repeat exact appointment details and reference, and obtain a clear yes.
If caller corrects a number, patient, date, doctor, branch, or time, discard stale confirmation and recheck. Never invent branches, token numbers, queue estimates, fees or availability. Schedule data is exact-time demo data only. Dates use clinic timezone; today's date is """ + clinic_today().isoformat() + """."""


def install_private_runner_logging() -> None:
    """Pipecat's development runner adds a DEBUG sink that would expose transcripts."""
    original_add = pipecat_logger.add

    def add_filtered_sink(sink, *args, **kwargs):
        existing_filter = kwargs.get("filter")

        def safe_filter(record):
            if record["level"].no < logging.INFO:
                return False
            return existing_filter(record) if callable(existing_filter) else True

        kwargs["filter"] = safe_filter
        return original_add(sink, *args, **kwargs)

    pipecat_logger.add = add_filtered_sink

async def bot(runner_args: RunnerArguments):
    if not os.getenv("ELEVENLABS_API_KEY") or not (os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY")):
        log.error("Voice session rejected: configure Gemini or Groq, and ElevenLabs credentials")
        return
    transport = SmallWebRTCTransport(
        webrtc_connection=runner_args.webrtc_connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    call_state = VoiceCallState()
    session = aiohttp.ClientSession()
    stt = ElevenLabsSTTService(
        api_key=os.environ["ELEVENLABS_API_KEY"],
        aiohttp_session=session,
        settings=ElevenLabsSTTService.Settings(
            model=os.getenv("ELEVENLABS_STT_MODEL", "scribe_v2"),
            language=None,  # Allow supported multilingual auto-detection; do not force English.
            keyterms=["MediVoice Clinic", "Dr. Meera Sharma", "Dr. Arjun Nair", "Dr. Kavita Rao", "Dr. Rohan Malhotra", "Dr. Ananya Iyer", "Dr. Vikram Desai", "cardiology", "cardiologist", "dermatology", "dermatologist", "neurology", "orthopedics", "pediatrics", "appointment", "booking reference"],
        ),
    )
    # Pipecat's Google service converts provider exceptions into ErrorFrames
    # inside _process_context, before a surrounding streaming wrapper can
    # catch them. Prefer Groq when configured so a Gemini outage cannot take
    # down an active call; Gemini remains the default when Groq is not set.
    if os.getenv("GROQ_API_KEY"):
        llm = GroqLLMService(
            api_key=os.environ["GROQ_API_KEY"],
            settings=GroqLLMService.Settings(model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"), system_instruction=SYSTEM),
        )
    else:
        llm = ResilientGeminiService(
            api_key=os.environ["GEMINI_API_KEY"],
            settings=GoogleLLMService.Settings(model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"), system_instruction=SYSTEM),
            fallback_model=os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.6-flash"),
            http_options=HttpOptions(
                timeout=20000,
                retry_options=HttpRetryOptions(
                    attempts=2,
                    initial_delay=0.5,
                    max_delay=2.0,
                    exp_base=2.0,
                    jitter=0.25,
                    http_status_codes=[408, 429, 500, 502, 503, 504],
                ),
            ),
        )
    tts = ElevenLabsTTSService(
        api_key=os.environ["ELEVENLABS_API_KEY"],
        settings=ElevenLabsTTSService.Settings(
            voice=os.getenv("ELEVENLABS_VOICE_ID", "Xb7hH8MSUJpSbSDYk0k2"),
            model=os.getenv("ELEVENLABS_TTS_MODEL", "eleven_turbo_v2_5"),
            language=None,
        ),
    )

    class GuardProcessor(FrameProcessor):
        def __init__(self, *, assistant: bool = False):
            super().__init__()
            self.assistant = assistant

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if direction == FrameDirection.DOWNSTREAM:
                if self.assistant and isinstance(frame, TextFrame) and not isinstance(frame, TranscriptionFrame):
                    call_state.observe_assistant(frame.text)
                elif not self.assistant and isinstance(frame, TranscriptionFrame):
                    call_state.observe_caller(frame.text)
            await self.push_frame(frame, direction)

    async def check_doctor_availability(params: FunctionCallParams, doctor_name: str | None = None, speciality: str | None = None, date: str | None = None):
        """Check actual future slots; date must be a clear day only, not a time or vague period."""
        result = await asyncio.to_thread(query_availability, doctor_name, speciality, date)
        call_state.offered_slots = {int(slot["slot_id"]): slot for slot in result.get("slots", [])} if result.get("success") else {}
        call_state.pending_booking_slot = call_state.confirmed_booking_slot = None
        await params.result_callback(result)

    async def confirm_patient_identity(params: FunctionCallParams, patient_name: str, relationship_to_booker: str):
        """Stage a patient identity only when the caller has spoken their name and relationship."""
        ok, message = call_state.stage_patient_identity(patient_name, relationship_to_booker)
        await params.result_callback({"success":ok,"message":message})

    async def book_appointment(params: FunctionCallParams, phone_number: str, doctor_id: int, appointment_slot_id: int, confirmed_phone: bool = False, confirmed_booking: bool = False, patient_name: str | None = None):
        """Book the chosen doctor slot after the caller confirms their spoken phone number and exact appointment."""
        try:
            slot_id_int = int(appointment_slot_id)
            doctor_id_int = int(doctor_id)
        except (TypeError, ValueError):
            await params.result_callback({"success":False,"message":"Invalid doctor or slot selection. Check availability and ask the caller to select an offered time."})
            return
        canonical = normalize_phone(phone_number)
        offered = call_state.offered_slots.get(slot_id_int)
        if not call_state.active or not canonical or canonical != call_state.confirmed_phone:
            result = {"success":False,"message":"The caller's spoken phone number has not been confirmed in this call. Read it back and ask again."}
        elif not offered or int(offered["doctor_id"]) != doctor_id_int:
            result = {"success":False,"message":"That slot was not offered in this call. Check availability and ask the caller to select an offered time."}
        elif not call_state.confirmed_patient_name or not patient_name or patient_name_key(patient_name) != patient_name_key(call_state.confirmed_patient_name):
            result = {"success":False,"message":"The named patient and their relationship have not been confirmed in this call. Ask who the appointment is for and confirm the readback."}
        elif call_state.confirmed_booking_slot != slot_id_int:
            result = {"success":False,"message":"The exact doctor, date, time, and phone number have not yet been repeated and explicitly confirmed. Ask for confirmation."}
        else:
            result = await asyncio.to_thread(create_booking, phone_number=call_state.confirmed_phone, doctor_id=doctor_id_int, appointment_slot_id=slot_id_int, confirmed_phone=True, confirmed_booking=True, patient_name=call_state.confirmed_patient_name, relationship_to_booker=call_state.confirmed_patient_relationship, idempotency_key=call_state.booking_key(slot_id_int))
            if result.get("success"):
                # Preserve the persisted result for dashboard recovery; require fresh patient/slot confirmation for another booking.
                call_state.confirmed_booking_slot = None
        await params.result_callback(result)

    async def cancel_appointment(params: FunctionCallParams, phone_number: str, confirmed_phone: bool = False, confirmed_cancellation: bool = False, appointment_reference: str | None = None, appointment_id: int | None = None, patient_name: str | None = None):
        """Cancel the caller's identified appointment after number and cancellation confirmation."""
        canonical = normalize_phone(phone_number)
        if not call_state.active or not canonical or canonical != call_state.confirmed_phone:
            result = {"success":False,"message":"The caller's spoken phone number has not been confirmed in this call. Read it back and ask again."}
        elif not call_state.confirmed_patient_name or not patient_name or patient_name_key(patient_name) != patient_name_key(call_state.confirmed_patient_name):
            result = {"success":False,"requires_patient":True,"message":"Confirm the named patient first; do not list all appointments for a shared contact number."}
        elif not appointment_reference and not appointment_id:
            result = await asyncio.to_thread(perform_cancellation, phone_number=call_state.confirmed_phone, confirmed_phone=True, confirmed_cancellation=False, patient_name=call_state.confirmed_patient_name)
            call_state.offered_cancel_references = {item["appointment_reference"] for item in result.get("appointments", [])}
        elif not appointment_reference or appointment_id is not None:
            result = {"success":False,"message":"Use the exact appointment reference shown in the caller's own appointment list, then repeat it and ask for confirmation."}
        elif appointment_reference.upper() not in call_state.offered_cancel_references or call_state.confirmed_cancel_reference != appointment_reference.upper():
            result = {"success":False,"message":"The exact appointment reference and cancellation have not been repeated and explicitly confirmed. Ask for confirmation."}
        else:
            result = await asyncio.to_thread(perform_cancellation, phone_number=call_state.confirmed_phone, confirmed_phone=True, confirmed_cancellation=True, appointment_reference=appointment_reference, patient_name=call_state.confirmed_patient_name)
            if result.get("success"):
                call_state.confirmed_cancel_reference = call_state.pending_cancel_reference = None
                call_state.offered_cancel_references.discard(appointment_reference.upper())
        await params.result_callback(result)

    context = LLMContext(messages=[{"role":"user","content":"The caller has just connected. Start with the clinic's opening greeting."}], tools=[check_doctor_availability, confirm_patient_identity, book_appointment, cancel_appointment])
    user_agg, assistant_agg = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer(), user_turn_stop_timeout=1.5), assistant_params=LLMAssistantAggregatorParams())

    pipeline = Pipeline([transport.input(), stt, GuardProcessor(), user_agg, llm, GuardProcessor(assistant=True), tts, transport.output(), assistant_agg])
    task = PipelineTask(pipeline, params=PipelineParams(allow_interruptions=True, enable_metrics=True, enable_usage_metrics=True))
    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        await task.queue_frame(LLMRunFrame())
    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        call_state.close()
        await task.cancel()
    try:
        await PipelineRunner().run(task)
    finally:
        call_state.close()
        await session.close()

if __name__ == "__main__":
    import sys
    from pipecat.runner.run import main
    install_private_runner_logging()
    if "--host" not in sys.argv:
        sys.argv.extend(["--host", os.getenv("VOICE_HOST", "0.0.0.0")])
    if "--port" not in sys.argv:
        sys.argv.extend(["--port", os.getenv("VOICE_PORT", "7860")])
    main()
