from types import SimpleNamespace
import httpx
import pytest
from google.genai import errors
from pydantic import BaseModel
from app.core.config import Settings
from app.providers.base import ImageInput, ProviderError
from app.providers.gemini import GeminiVisionProvider
from app.providers.mock import MockVisionProvider
from app.domain.observations import VisionObservations

class Result(BaseModel):
    label: str

def settings(**kwargs):
    return Settings(_env_file=None, gemini_api_key="test-key", **kwargs)

def test_mock_and_multiple_images():
    provider = MockVisionProvider({"label": "rack"})
    images = [ImageInput(b"image", "image/png"), ImageInput(b"image", "image/jpeg")]
    assert provider.analyze_images("describe", images, Result).label == "rack"
    assert provider.analyze_image("describe", images[0], Result).label == "rack"
    with pytest.raises(ValueError):
        ImageInput(b"x", "text/plain")

def test_missing_key_is_not_available():
    provider = GeminiVisionProvider(Settings(_env_file=None, gemini_api_key=""))
    assert not provider.is_available()
    with pytest.raises(ProviderError, match="required"):
        provider.generate_structured("hello", Result)

def test_gemini_request_and_retry():
    calls, delays = [], []
    def generate_content(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise httpx.ReadTimeout("secret")
        return SimpleNamespace(text='{"label":"rack"}')
    provider = GeminiVisionProvider(settings(ai_max_retries=1), client=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)), sleep=delays.append)
    result = provider.analyze_images("describe", [ImageInput(b"x", "image/png"), ImageInput(b"y", "image/jpeg")], Result)
    assert result.label == "rack" and delays == [1] and len(calls) == 2
    assert len(calls[0]["contents"]) == 3
    assert calls[0]["config"].response_mime_type == "application/json"

@pytest.mark.parametrize(("status", "expected"), [(429, "quota_or_rate_limit"), (401, "authentication_or_permission"), (403, "authentication_or_permission"), (503, "provider_unavailable")])
def test_normalization(status, expected):
    provider = GeminiVisionProvider(settings())
    error = provider.normalize_error(errors.APIError(status, {"error": {"message": "secret"}}))
    assert error.code == expected and "secret" not in str(error)

def test_invalid_json_is_rejected_without_retry():
    calls = []
    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text="not json")
    provider = GeminiVisionProvider(settings(), client=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    with pytest.raises(ProviderError) as error:
        provider.generate_structured("hello", Result)
    assert error.value.code == "invalid_response" and len(calls) == 1


def test_truncated_response_is_classified_before_json_parsing():
    reply = SimpleNamespace(text='{"label":', candidates=[SimpleNamespace(finish_reason='MAX_TOKENS')])
    provider = GeminiVisionProvider(settings(ai_max_retries=0), client=SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kwargs: reply)))
    with pytest.raises(ProviderError) as error:
        provider.generate_structured('hello', Result)
    assert error.value.code == 'invalid_response' and 'token limit' in str(error.value)


def test_configured_thinking_level_is_forwarded():
    calls = []
    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text='{"label":"rack"}')
    provider = GeminiVisionProvider(settings(gemini_thinking_level='LOW', ai_max_output_tokens=8192), client=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    assert provider.generate_structured('hello', Result).label == 'rack'
    assert calls[0]['config'].thinking_config.thinking_level.value == 'LOW'
    assert calls[0]['config'].max_output_tokens == 8192


def test_provider_diagnostics_do_not_log_error_details(monkeypatch):
    from app.providers import gemini
    messages = []
    monkeypatch.setattr(gemini.logger, 'warning', lambda message, *args: messages.append(message % args))
    def fail(**kwargs):
        raise httpx.ConnectError('sensitive request detail')
    provider = GeminiVisionProvider(settings(ai_max_retries=0), client=SimpleNamespace(models=SimpleNamespace(generate_content=fail)))
    with pytest.raises(ProviderError) as error:
        provider.generate_structured('private prompt', Result)
    assert error.value.code == 'provider_unavailable'
    assert len(messages) == 1 and 'ConnectError' in messages[0]
    assert 'sensitive' not in messages[0] and 'private' not in messages[0] and 'test-key' not in messages[0]


def test_gemini_schema_removes_large_array_bounds_but_pydantic_still_enforces_them():
    from app.providers.gemini import _gemini_response_schema
    original = VisionObservations.model_json_schema()
    reduced = _gemini_response_schema(VisionObservations)
    assert original['properties']['detections']['maxItems'] == 1000
    assert 'maxItems' not in reduced['properties']['detections']
    assert 'maxItems' not in reduced['$defs']['VisualDetection']['properties']['attributes']
    assert reduced['properties']['detections']['items'] == original['properties']['detections']['items']
    with pytest.raises(ValueError):
        VisionObservations.model_validate({'scene': 'warehouse', 'partial_visibility': True,
                                           'ambiguous_arrangement': False, 'detections': [], 'notes': ['x'] * 31})
