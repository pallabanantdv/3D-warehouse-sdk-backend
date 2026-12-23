import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

logger = logging.getLogger("warehouse_ai")


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        if request.url.path.startswith('/api/v1/digital-twin'):
            from app.api.access import error_envelope
            return JSONResponse(status_code=exc.status_code, content=error_envelope('http_' + str(exc.status_code), str(exc.detail)), headers=exc.headers)
        return JSONResponse(status_code=exc.status_code, content={"code": "http_error", "message": str(exc.detail)}, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        if request.url.path.startswith('/api/v1/digital-twin'):
            from app.api.access import error_envelope
            return JSONResponse(status_code=422, content=error_envelope('validation_error', 'Invalid request.'))
        return JSONResponse(status_code=422, content={"code": "validation_error", "message": "Invalid request."})

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled request error")
        if request.url.path.startswith('/api/v1/digital-twin'):
            from app.api.access import error_envelope
            return JSONResponse(status_code=500, content=error_envelope('internal_error', 'Internal server error.'))
        return JSONResponse(status_code=500, content={"code": "internal_error", "message": "Internal server error."})
