"""Opt-in only: GEMINI_INTEGRATION_IMAGE plus RUN_GEMINI_INTEGRATION=1."""
import os
from pathlib import Path
import pytest
from app.core.config import get_settings
from app.providers.gemini import GeminiVisionProvider
from app.services.image_processing import ImageLimits, ImageProcessor, InputImage
from app.services.warehouse_analysis import WarehouseAnalysisService


@pytest.mark.skipif(os.getenv('RUN_GEMINI_INTEGRATION') != '1', reason='Explicit live Gemini opt-in required')
def test_live_gemini_image():
    path = os.getenv('GEMINI_INTEGRATION_IMAGE')
    if not path:
        pytest.fail('Set GEMINI_INTEGRATION_IMAGE to a local image path')
    settings = get_settings()
    provider = GeminiVisionProvider(settings)
    if not provider.is_available():
        pytest.fail('Configure GEMINI_API_KEY and GEMINI_MODEL')
    images = ImageProcessor(ImageLimits()).process([InputImage(Path(path).read_bytes())])
    result = WarehouseAnalysisService(provider, provider_name='gemini', model_name=settings.gemini_model).analyze(images)
    assert result.scene in ('warehouse', 'uncertain', 'non_warehouse', 'refused')
