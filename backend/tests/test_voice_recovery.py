import asyncio

import pytest
from pipecat.services.google.llm import GoogleLLMService

from app.voice import ResilientGeminiService


class TemporaryUnavailable(Exception):
    code = 503


def make_service():
    return ResilientGeminiService(
        api_key="test-key-not-used",
        settings=GoogleLLMService.Settings(model="primary-model"),
        fallback_model="stable-fallback",
    )


def test_gemini_service_falls_back_once_before_any_output(monkeypatch):
    async def fake_stream(self, context):
        if self._settings.model == "primary-model":
            raise TemporaryUnavailable("temporary")
        yield "fallback response"

    monkeypatch.setattr(GoogleLLMService, "_stream_response", fake_stream)
    service = make_service()
    chunks = asyncio.run(_collect(service))
    assert chunks == ["fallback response"]
    assert service._settings.model == "stable-fallback"
    assert service.fallback_active is True


def test_gemini_service_does_not_replay_after_partial_output(monkeypatch):
    async def fake_stream(self, context):
        yield "partial primary response"
        raise TemporaryUnavailable("temporary")

    monkeypatch.setattr(GoogleLLMService, "_stream_response", fake_stream)
    service = make_service()

    async def run():
        output = []
        with pytest.raises(TemporaryUnavailable):
            async for chunk in ResilientGeminiService._stream_response(service, None):
                output.append(chunk)
        return output

    assert asyncio.run(run()) == ["partial primary response"]
    assert service._settings.model == "primary-model"
    assert service.fallback_active is False


async def _collect(service):
    return [chunk async for chunk in service._stream_response(None)]
