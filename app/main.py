import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.health import router as health_router
from app.api.routes.images import router as images_router
from app.api.upload_limit import UploadBodyLimit
from app.api.access import DigitalTwinAccess
from app.adapters.local_access import LocalAccessPolicy
from app.api.routes.digital_twin import router as digital_twin_router
from app.api.routes.images import image_limits
from app.providers.gemini import GeminiVisionProvider
from app.services.image_processing import ImageProcessor
from app.services.digital_twin_jobs import InMemoryJobManager
from app.services.warehouse_analysis import WarehouseAnalysisService
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging


def create_app(*, access_policy=None, analysis_factory=None, provider_available=None) -> FastAPI:
    settings = get_settings()
    if '*' in settings.cors_origins:
        raise ValueError('Wildcard CORS origins are not allowed')
    configure_logging(settings.log_level)
    if analysis_factory is None:
        def analysis_factory(config):
            return WarehouseAnalysisService(GeminiVisionProvider(settings), provider_name='gemini', model_name=settings.gemini_model,
                                            max_repairs=config.max_repairs, max_detections=config.max_detections)
    manager = InMemoryJobManager(ImageProcessor(image_limits()), analysis_factory, settings.job_max_concurrent,
                                 settings.job_max_jobs, settings.job_ttl_seconds, settings.job_rate_limit, settings.job_rate_window_seconds)
    @asynccontextmanager
    async def lifespan(app):
        async def janitor():
            while True:
                await asyncio.sleep(min(settings.job_ttl_seconds, 60))
                manager.cleanup()
        task = asyncio.create_task(janitor())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError): await task
            manager.close()
    application = FastAPI(title=settings.app_name, version="0.1.0", description="Local warehouse digital twin API.", lifespan=lifespan)
    application.state.settings = settings
    application.state.jobs = manager
    application.state.provider_available = provider_available or (lambda: GeminiVisionProvider(settings).is_available())
    application.add_middleware(UploadBodyLimit, max_bytes=settings.max_request_size_mb * 1024 * 1024)
    application.add_middleware(DigitalTwinAccess, policy=access_policy or LocalAccessPolicy(settings.cors_origins))
    application.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                               allow_methods=["GET", "POST", "DELETE", "OPTIONS"], allow_headers=["*"])
    register_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(health_router, prefix="/api/v1")
    application.include_router(images_router, prefix="/api/v1")
    application.include_router(digital_twin_router, prefix="/api/v1")
    return application


app = create_app()
