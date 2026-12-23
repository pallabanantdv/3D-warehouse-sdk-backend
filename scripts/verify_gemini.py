"""Explicit opt-in live connectivity check: python -m scripts.verify_gemini."""
import sys
from pydantic import BaseModel
from app.core.config import get_settings
from app.providers.base import ProviderError
from app.providers.gemini import GeminiVisionProvider

class Reply(BaseModel):
    answer: str

def main() -> int:
    provider = GeminiVisionProvider(get_settings())
    if not provider.is_available():
        print("Not configured: set GEMINI_API_KEY and GEMINI_MODEL.")
        return 1
    try:
        provider.generate_structured("Reply with a short greeting.", Reply)
    except ProviderError as error:
        print(f"Gemini verification failed: {error.code}: {error}")
        return 1
    print("Gemini structured response verified.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
