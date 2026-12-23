import base64
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.services.image_processing import ImageLimits, ImageProcessingError, ImageProcessor, InputImage

router = APIRouter(tags=['images'])


def image_limits() -> ImageLimits:
    settings = get_settings()
    return ImageLimits(max_image_bytes=settings.max_image_size_mb * 1024 * 1024,
                       max_images=settings.max_images_per_request,
                       max_total_bytes=settings.max_request_size_mb * 1024 * 1024,
                       max_dimension=settings.max_image_dimension, max_total_pixels=settings.max_total_pixels,
                       output_max_dimension=settings.processed_max_dimension,
                       thumbnail_max_dimension=settings.thumbnail_max_dimension, jpeg_quality=settings.image_jpeg_quality)


@router.post('/images/preprocess', summary='Validate and preprocess warehouse and optional floor plan images')
async def preprocess_images(images: Annotated[list[UploadFile], File(description='Warehouse images')],
                            floor_plans: Annotated[list[UploadFile] | None, File(description='Optional floor plan images')] = None):
    limits = image_limits()
    uploads = [(image, 'warehouse') for image in images] + [(image, 'floor_plan') for image in floor_plans or []]
    if not images or len(uploads) > limits.max_images:
        raise HTTPException(status_code=413, detail='Invalid number of images.')
    inputs = []
    try:
        for upload, role in uploads:
            data = await upload.read(limits.max_image_bytes + 1)
            if len(data) > limits.max_image_bytes:
                raise HTTPException(status_code=413, detail='An image exceeds the per-image limit.')
            inputs.append(InputImage(data=data, role=role))
        processed = await run_in_threadpool(ImageProcessor(limits).process, inputs)
    except ImageProcessingError as error:
        status = 413 if error.code in ('image_count', 'image_size', 'request_size', 'dimensions', 'pixels', 'decompression_bomb') else 422
        raise HTTPException(status_code=status, detail=str(error)) from None
    return {'images': [{'id': image.id, 'role': image.role, 'originalFormat': image.original_format,
                        'originalWidth': image.original_width, 'originalHeight': image.original_height,
                        'width': image.width, 'height': image.height, 'originalSizeBytes': image.original_size_bytes,
                        'mimeType': image.mime_type, 'dataBase64': base64.b64encode(image.data).decode('ascii'),
                        'thumbnailBase64': base64.b64encode(image.thumbnail).decode('ascii')} for image in processed]}
