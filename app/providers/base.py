"""Provider contracts independent of web frameworks and vendors."""
from dataclasses import dataclass
from typing import Protocol, TypeVar
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
SUPPORTED_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"})

@dataclass(frozen=True)
class ImageInput:
    data: bytes
    mime_type: str

    def __post_init__(self) -> None:
        if not self.data or self.mime_type not in SUPPORTED_IMAGE_TYPES:
            raise ValueError("Image must contain bytes and use a supported MIME type.")

class ProviderError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code, self.retryable = code, retryable

class VisionProvider(Protocol):
    def is_available(self) -> bool: ...
    def analyze_image(self, prompt: str, image: ImageInput, schema: type[T]) -> T: ...
    def analyze_images(self, prompt: str, images: list[ImageInput], schema: type[T]) -> T: ...
    def generate_structured(self, prompt: str, schema: type[T]) -> T: ...
    def normalize_error(self, error: Exception) -> ProviderError: ...
