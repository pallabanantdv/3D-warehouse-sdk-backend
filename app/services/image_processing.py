"""Bounded image preprocessing independent of HTTP and storage frameworks."""
from dataclasses import dataclass
from io import BytesIO
from typing import Callable, Literal
from uuid import uuid4
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError


class ImageProcessingError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ImageLimits:
    max_image_bytes: int = 10 * 1024 * 1024
    max_images: int = 5
    max_total_bytes: int = 55 * 1024 * 1024
    max_dimension: int = 12000
    max_total_pixels: int = 80_000_000
    output_max_dimension: int = 4096
    thumbnail_max_dimension: int = 512
    jpeg_quality: int = 92

    def __post_init__(self):
        if min(self.max_image_bytes, self.max_images, self.max_total_bytes, self.max_dimension,
               self.max_total_pixels, self.output_max_dimension, self.thumbnail_max_dimension) < 1 or not 1 <= self.jpeg_quality <= 100:
            raise ValueError('Invalid image limits')


@dataclass(frozen=True)
class InputImage:
    data: bytes
    role: Literal['warehouse', 'floor_plan'] = 'warehouse'


@dataclass(frozen=True)
class ProcessedImage:
    id: str
    role: Literal['warehouse', 'floor_plan']
    original_format: str
    original_width: int
    original_height: int
    width: int
    height: int
    original_size_bytes: int
    mime_type: str
    data: bytes
    thumbnail: bytes


class ImageProcessor:
    def __init__(self, limits: ImageLimits, *, original_sink: Callable[[str, InputImage], None] | None = None):
        self.limits, self.original_sink = limits, original_sink

    def process(self, inputs: list[InputImage]) -> list[ProcessedImage]:
        limits = self.limits
        if not inputs or len(inputs) > limits.max_images:
            raise ImageProcessingError('image_count', 'Invalid number of images.')
        if any(not item.data or len(item.data) > limits.max_image_bytes for item in inputs):
            raise ImageProcessingError('image_size', 'An image is empty or exceeds the per-image limit.')
        if sum(len(item.data) for item in inputs) > limits.max_total_bytes:
            raise ImageProcessingError('request_size', 'Images exceed the total size limit.')
        if any(item.role not in ('warehouse', 'floor_plan') for item in inputs):
            raise ImageProcessingError('image_role', 'Invalid image role.')

        result: list[ProcessedImage] = []
        pixels = 0
        for item in inputs:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter('error', Image.DecompressionBombWarning)
                    with Image.open(BytesIO(item.data), formats=['JPEG', 'PNG', 'WEBP']) as probe:
                        fmt, (width, height) = probe.format, probe.size
                        if width > limits.max_dimension or height > limits.max_dimension:
                            raise ImageProcessingError('dimensions', 'Image dimensions exceed the configured limit.')
                        pixels += width * height
                        if pixels > limits.max_total_pixels:
                            raise ImageProcessingError('pixels', 'Total decoded pixels exceed the configured limit.')
                        if getattr(probe, 'n_frames', 1) != 1:
                            raise ImageProcessingError('unsupported_image', 'Animated images are not supported.')
                        probe.verify()
                    with Image.open(BytesIO(item.data), formats=['JPEG', 'PNG', 'WEBP']) as image:
                        image.load()
                        oriented = ImageOps.exif_transpose(image)
                        try:
                            # Composite transparency on white; output has no EXIF or other source metadata.
                            if 'A' in oriented.getbands() or 'transparency' in oriented.info:
                                rgba = oriented.convert('RGBA')
                                try:
                                    rgb = Image.new('RGB', rgba.size, 'white')
                                    rgb.paste(rgba, mask=rgba.getchannel('A'))
                                finally:
                                    rgba.close()
                            else:
                                rgb = oriented.convert('RGB')
                            try:
                                rgb.thumbnail((limits.output_max_dimension, limits.output_max_dimension), Image.Resampling.LANCZOS)
                                out = BytesIO()
                                rgb.save(out, format='JPEG', quality=limits.jpeg_quality, subsampling=0)
                                thumb = rgb.copy()
                                try:
                                    thumb.thumbnail((limits.thumbnail_max_dimension, limits.thumbnail_max_dimension), Image.Resampling.LANCZOS)
                                    thumbnail = BytesIO()
                                    thumb.save(thumbnail, format='JPEG', quality=limits.jpeg_quality, subsampling=0)
                                finally:
                                    thumb.close()
                                result.append(ProcessedImage(str(uuid4()), item.role, fmt or '', width, height,
                                                             rgb.width, rgb.height, len(item.data), 'image/jpeg', out.getvalue(), thumbnail.getvalue()))
                            finally:
                                rgb.close()
                        finally:
                            if oriented is not image:
                                oriented.close()
            except ImageProcessingError:
                raise
            except (Image.DecompressionBombWarning, Image.DecompressionBombError):
                raise ImageProcessingError('decompression_bomb', 'Image exceeds safe decoded size.') from None
            except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
                raise ImageProcessingError('invalid_image', 'Image is corrupt or its format is unsupported.') from None
        # Optional host-owned persistence is deliberately invoked only after the entire batch validates.
        if self.original_sink is not None:
            for original, processed in zip(inputs, result):
                self.original_sink(processed.id, original)
        return result
