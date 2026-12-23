"""Deterministic explicitly supplied responses for offline tests and development."""
from typing import Any
from app.providers.base import ImageInput, ProviderError, T

class MockVisionProvider:
    def __init__(self, response: dict[str, Any]):
        self.response = response
    def is_available(self) -> bool:
        return True
    def normalize_error(self, error: Exception) -> ProviderError:
        return ProviderError("mock_error", "Mock provider failed.")
    def generate_structured(self, prompt: str, schema: type[T]) -> T:
        return schema.model_validate(self.response)
    def analyze_image(self, prompt: str, image: ImageInput, schema: type[T]) -> T:
        return self.analyze_images(prompt, [image], schema)
    def analyze_images(self, prompt: str, images: list[ImageInput], schema: type[T]) -> T:
        if not images:
            raise ValueError("At least one image is required.")
        return self.generate_structured(prompt, schema)
