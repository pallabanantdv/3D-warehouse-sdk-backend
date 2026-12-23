import json
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.contracts import WarehouseAnalysisResult, normalize_analysis
from app.services.digital_twin_jobs import AnalysisConfig, DuplicateJobError, JobCapacityError, JobRateLimitError
from app.services.image_processing import InputImage
from app.services.layout_generation import LayoutGenerationConfig

router = APIRouter(prefix='/digital-twin', tags=['digital twin'])


class JobResponse(BaseModel):
    id: str | None
    status: str
    analysis: dict[str, Any] | None
    layout: dict[str, Any] | None
    warnings: list[dict[str, Any]]
    error: dict[str, str] | None
    metadata: dict[str, Any]
    model_config = ConfigDict(json_schema_extra={'example': {'id': 'job-id', 'status': 'queued', 'analysis': None,
        'layout': None, 'warnings': [], 'error': None, 'metadata': {'operation': 'generate'}}})


class ValidateRequest(BaseModel):
    layout: dict[str, Any] = Field(description='Version 1.0 warehouse analysis layout contract')
    max_entities: int = Field(default=10000, ge=1, le=50000)


@router.get('/capabilities', response_model=JobResponse, summary='Get local service capabilities')
def capabilities(request: Request):
    settings = request.app.state.settings
    return {'id': str(uuid4()), 'status': 'completed', 'analysis': None, 'layout': None, 'warnings': [], 'error': None,
            'metadata': {'image_formats': ['JPEG', 'PNG', 'WEBP'], 'schema_versions': ['1.0'],
                         'provider_configured': request.app.state.provider_available(), 'max_images': settings.max_images_per_request,
                         'max_image_size_mb': settings.max_image_size_mb, 'max_request_size_mb': settings.max_request_size_mb}}


async def submit(request: Request, images: list[UploadFile] | None, floor_plans: list[UploadFile] | None,
                 analysis_config: str, layout_config: str, generate: bool):
    limits = request.app.state.jobs.processor.limits
    uploads = [(item, 'warehouse') for item in images or []] + [(item, 'floor_plan') for item in floor_plans or []]
    if not uploads or len(uploads) > limits.max_images:
        raise HTTPException(status_code=413, detail='Invalid number of images.')
    try:
        ac = AnalysisConfig.model_validate(json.loads(analysis_config))
        lc = LayoutGenerationConfig.model_validate(json.loads(layout_config))
        reference_fields = (ac.scale_image_index, ac.scale_description, ac.scale_length_meters)
        if any(v is not None for v in reference_fields) and (any(v is None for v in reference_fields) or ac.scale_image_index >= len(uploads)):
            raise ValueError('Invalid scale reference')
        if ac.image_labels is not None and (len(ac.image_labels) != len(uploads) or any((label == 'floor_plan') != (role == 'floor_plan') for label, (_, role) in zip(ac.image_labels, uploads))):
            raise ValueError('Invalid image labels')
        if ac.image_directions is not None and (len(ac.image_directions) != len(uploads) or any(d is not None and len(d) > 200 for d in ac.image_directions)):
            raise ValueError('Invalid image directions')
    except (ValueError, ValidationError, TypeError):
        raise HTTPException(status_code=422, detail='Invalid analysis or layout configuration.') from None
    inputs = []
    for upload, role in uploads:
        data = await upload.read(limits.max_image_bytes + 1)
        if len(data) > limits.max_image_bytes:
            raise HTTPException(status_code=413, detail='An image exceeds the per-image limit.')
        inputs.append(InputImage(data=data, role=role))
    try:
        return request.app.state.jobs.submit(inputs, ac, lc, generate)
    except JobCapacityError:
        raise HTTPException(status_code=503, detail='Job capacity reached. Try again later.', headers={'Retry-After': '5'}) from None
    except DuplicateJobError:
        raise HTTPException(status_code=409, detail='An identical analysis is already in progress.') from None
    except JobRateLimitError:
        raise HTTPException(status_code=429, detail='Analysis request limit reached. Try again later.', headers={'Retry-After': str(request.app.state.jobs.rate_window_seconds)}) from None


@router.post('/analyze', response_model=JobResponse, status_code=202, summary='Submit images for asynchronous analysis')
async def analyze(request: Request, images: Annotated[list[UploadFile] | None, File(description='Repeated warehouse image files')] = None,
                  floor_plans: Annotated[list[UploadFile] | None, File(description='Optional floor plan files')] = None,
                  analysis_config: Annotated[str, Form(description='JSON object, e.g. {"max_repairs":1}')] = '{}'):
    return await submit(request, images, floor_plans, analysis_config, '{}', False)


@router.post('/generate', response_model=JobResponse, status_code=202, summary='Submit images for analysis and layout generation')
async def generate(request: Request, images: Annotated[list[UploadFile] | None, File(description='Repeated warehouse image files')] = None,
                   floor_plans: Annotated[list[UploadFile] | None, File(description='Optional floor plan files')] = None,
                   analysis_config: Annotated[str, Form(description='JSON object, e.g. {"max_repairs":1}')] = '{}',
                   layout_config: Annotated[str, Form(description='JSON object, e.g. {"references":{"rack_width":2.4}}')] = '{}'):
    return await submit(request, images, floor_plans, analysis_config, layout_config, True)


@router.post('/validate', response_model=JobResponse, summary='Validate a versioned warehouse layout')
def validate(payload: ValidateRequest):
    try:
        result = normalize_analysis(WarehouseAnalysisResult.model_validate(payload.layout), payload.max_entities)
    except (ValidationError, ValueError):
        raise HTTPException(status_code=422, detail='Warehouse layout is invalid.') from None
    return {'id': str(uuid4()), 'status': 'completed', 'analysis': None, 'layout': result.model_dump(mode='json', by_alias=True),
            'warnings': [w.model_dump(by_alias=True) for w in result.warnings], 'error': None,
            'metadata': {'validation': 'contract and hierarchy only; geometry is not assessed'}}


@router.get('/jobs/{job_id}', response_model=JobResponse, summary='Poll a job')
def get_job(job_id: str, request: Request):
    result = request.app.state.jobs.snapshot(job_id)
    if result is None: raise HTTPException(status_code=404, detail='Job not found or expired.')
    return result


@router.delete('/jobs/{job_id}', response_model=JobResponse, summary='Cancel a job')
def cancel_job(job_id: str, request: Request):
    result = request.app.state.jobs.cancel(job_id)
    if result is None: raise HTTPException(status_code=404, detail='Job not found or expired.')
    return result
