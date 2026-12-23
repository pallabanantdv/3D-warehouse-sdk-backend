"""Gemini adapter; provider exception details are never returned to callers."""
import json
import logging
import time
from collections.abc import Callable
import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError
from app.core.config import Settings
from app.providers.base import ImageInput, ProviderError, T

logger = logging.getLogger('warehouse_ai.gemini')


def _gemini_response_schema(schema: type[T]) -> dict:
    """Remove costly array bounds from Gemini's grammar, retaining local validation."""
    def simplify(node):
        if isinstance(node, list):
            return [simplify(value) for value in node]
        if not isinstance(node, dict):
            return node
        result = {}
        for key, value in node.items():
            if key in ('minItems', 'maxItems'):
                continue
            if key in ('properties', '$defs', 'definitions', 'patternProperties') and isinstance(value, dict):
                result[key] = {name: simplify(definition) for name, definition in value.items()}
            else:
                result[key] = simplify(value)
        return result
    return simplify(schema.model_json_schema())


class GeminiVisionProvider:
    def __init__(self, settings: Settings, *, client=None, sleep: Callable[[float], None] = time.sleep):
        self.settings, self._client, self._sleep = settings, client, sleep

    def is_available(self) -> bool:
        """Configuration check only, not a connectivity or credential check."""
        return bool(self.settings.gemini_api_key.get_secret_value().strip() and self.settings.gemini_model.strip())

    def normalize_error(self, error: Exception) -> ProviderError:
        if isinstance(error, ProviderError):
            return error
        if isinstance(error, (httpx.TimeoutException, TimeoutError)):
            return ProviderError("timeout", "AI provider request timed out.", True)
        if isinstance(error, (httpx.TransportError, ConnectionError)):
            return ProviderError("provider_unavailable", "AI provider is unavailable.", True)
        if isinstance(error, errors.APIError):
            if error.code == 429:
                return ProviderError("quota_or_rate_limit", "AI provider quota or rate limit exceeded.")
            if error.code in (401, 403):
                return ProviderError("authentication_or_permission", "AI provider authentication or access was rejected.")
            if error.code in (408, 500, 502, 503, 504):
                return ProviderError("provider_unavailable", "AI provider is temporarily unavailable.", True)
            return ProviderError("provider_error", "AI provider rejected the request.")
        if isinstance(error, (ValueError, ValidationError)):
            return ProviderError("invalid_response", "AI provider returned an invalid structured response.")
        return ProviderError("provider_error", "AI provider request failed.")

    def generate_structured(self, prompt: str, schema: type[T]) -> T:
        return self._generate(prompt, [], schema)

    def analyze_image(self, prompt: str, image: ImageInput, schema: type[T]) -> T:
        return self.analyze_images(prompt, [image], schema)

    def analyze_images(self, prompt: str, images: list[ImageInput], schema: type[T]) -> T:
        if not images:
            raise ValueError("At least one image is required.")
        return self._generate(prompt, images, schema)

    def _generate(self, prompt: str, images: list[ImageInput], schema: type[T]) -> T:
        if not self.is_available():
            raise ProviderError("not_configured", "Gemini API key and model are required.")
        try:
            if self._client is None:
                self._client = genai.Client(api_key=self.settings.gemini_api_key.get_secret_value(),
                    http_options=types.HttpOptions(timeout=int(self.settings.ai_timeout_seconds * 1000),
                                                  retry_options=types.HttpRetryOptions(attempts=1)))
            contents = [prompt, *(types.Part.from_bytes(data=image.data, mime_type=image.mime_type) for image in images)]
            config = types.GenerateContentConfig(response_mime_type="application/json",
                response_json_schema=_gemini_response_schema(schema), max_output_tokens=self.settings.ai_max_output_tokens,
                thinking_config=types.ThinkingConfig(thinking_level=self.settings.gemini_thinking_level) if self.settings.gemini_thinking_level else None)
            for attempt in range(self.settings.ai_max_retries + 1):
                try:
                    response = self._client.models.generate_content(model=self.settings.gemini_model, contents=contents, config=config)
                    feedback = getattr(response, 'prompt_feedback', None)
                    block = getattr(feedback, 'block_reason', None)
                    candidates = getattr(response, 'candidates', None) or []
                    finish = getattr(candidates[0], 'finish_reason', None) if candidates else None
                    if block and str(getattr(block, 'value', block)) not in ('0', 'BLOCK_REASON_UNSPECIFIED'):
                        raise ProviderError('refused', 'AI provider declined the request.')
                    if finish and str(getattr(finish, 'value', finish)) in ('SAFETY', 'RECITATION', 'PROHIBITED_CONTENT', 'BLOCKLIST'):
                        raise ProviderError('refused', 'AI provider declined the request.')
                    if finish and str(getattr(finish, 'value', finish)) == 'MAX_TOKENS':
                        logger.warning('Gemini response reached the configured output token limit; output may be incomplete.')
                        raise ProviderError('invalid_response', 'AI provider response exceeded the output token limit.')
                    return schema.model_validate(json.loads(response.text or ""))
                except Exception as error:
                    normalized = self.normalize_error(error)
                    # Only record safe classifications: provider messages may contain request data.
                    logger.warning('Gemini request failed: code=%s exception_type=%s http_status=%s attempt=%s',
                                   normalized.code, type(error).__name__,
                                   error.code if isinstance(error, errors.APIError) else None, attempt + 1)
                    if not normalized.retryable or attempt >= self.settings.ai_max_retries:
                        raise normalized from None
                    self._sleep(min(2 ** attempt, 8))
        except ProviderError:
            raise
        except Exception as error:
            raise self.normalize_error(error) from None
