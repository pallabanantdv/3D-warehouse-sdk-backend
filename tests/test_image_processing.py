import base64
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastapi import FastAPI
from PIL import Image

from app.main import app
from app.api.upload_limit import UploadBodyLimit
from app.services.image_processing import ImageLimits, ImageProcessingError, ImageProcessor, InputImage


def make_image(fmt='PNG', size=(80, 40), exif=None):
    with Image.new('RGB', size, 'red') as image:
        data = BytesIO()
        image.save(data, format=fmt, exif=exif or b'')
        return data.getvalue()


@pytest.mark.parametrize('fmt', ['JPEG', 'PNG', 'WEBP'])
def test_formats_and_thumbnails(fmt):
    result = ImageProcessor(ImageLimits(output_max_dimension=40, thumbnail_max_dimension=10)).process([InputImage(make_image(fmt))])[0]
    assert result.original_format == fmt
    assert (result.width, result.height) == (40, 20)
    with Image.open(BytesIO(result.thumbnail)) as image:
        assert image.size == (10, 5)
    with Image.open(BytesIO(result.data)) as image:
        assert image.format == 'JPEG' and not image.getexif()


def test_exif_orientation_and_metadata_removal():
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = 'private metadata'
    result = ImageProcessor(ImageLimits()).process([InputImage(make_image('JPEG', exif=exif))])[0]
    assert (result.width, result.height) == (40, 80)
    with Image.open(BytesIO(result.data)) as image:
        assert len(image.getexif()) == 0


@pytest.mark.parametrize(('inputs', 'limits', 'code'), [
    ([InputImage(b'bad')], ImageLimits(), 'invalid_image'),
    ([InputImage(make_image())], ImageLimits(max_image_bytes=10), 'image_size'),
    ([InputImage(make_image()), InputImage(make_image())], ImageLimits(max_images=1), 'image_count'),
    ([InputImage(make_image())], ImageLimits(max_total_bytes=10), 'request_size'),
    ([InputImage(make_image())], ImageLimits(max_dimension=50), 'dimensions'),
    ([InputImage(make_image()), InputImage(make_image())], ImageLimits(max_total_pixels=5000), 'pixels'),
])
def test_rejections(inputs, limits, code):
    with pytest.raises(ImageProcessingError) as caught:
        ImageProcessor(limits).process(inputs)
    assert caught.value.code == code


def test_failed_batch_does_not_store_originals_or_create_files(tmp_path, monkeypatch):
    monkeypatch.setattr('tempfile.tempdir', str(tmp_path))
    stored = []
    processor = ImageProcessor(ImageLimits(), original_sink=lambda *args: stored.append(args))
    with pytest.raises(ImageProcessingError):
        processor.process([InputImage(make_image()), InputImage(b'bad')])
    assert stored == [] and list(Path(tmp_path).iterdir()) == []


def test_decompression_bomb_is_rejected(monkeypatch):
    data = make_image()
    monkeypatch.setattr(Image, 'MAX_IMAGE_PIXELS', 1000)
    with pytest.raises(ImageProcessingError) as caught:
        ImageProcessor(ImageLimits()).process([InputImage(data)])
    assert caught.value.code == 'decompression_bomb'


def test_upload_detects_content_and_floor_plan():
    with TestClient(app, base_url='http://localhost', client=('127.0.0.1', 1234)) as client:
        response = client.post('/api/v1/images/preprocess', files=[
            ('images', ('misleading.jpg', make_image('PNG'), 'image/jpeg')),
            ('floor_plans', ('plan.webp', make_image('WEBP'), 'image/webp')),
        ])
    assert response.status_code == 200
    images = response.json()['images']
    assert [image['role'] for image in images] == ['warehouse', 'floor_plan']
    assert images[0]['originalFormat'] == 'PNG' and images[0]['id'] != images[1]['id']
    with Image.open(BytesIO(base64.b64decode(images[0]['dataBase64']))) as image:
        assert image.format == 'JPEG'


def test_upload_invalid_and_image_limit(monkeypatch):
    import app.api.routes.images as route
    monkeypatch.setattr(route, 'image_limits', lambda: replace(ImageLimits(), max_image_bytes=20))
    with TestClient(app, base_url='http://localhost', client=('127.0.0.1', 1234)) as client:
        assert client.post('/api/v1/images/preprocess', files={'images': ('a.png', b'bad', 'image/png')}).status_code == 422
        assert client.post('/api/v1/images/preprocess', files={'images': ('a.png', b'x' * 21, 'image/png')}).status_code == 413


def test_full_multipart_limit_is_enforced_before_parsing():
    application = FastAPI()
    application.add_middleware(UploadBodyLimit, max_bytes=200)
    with TestClient(application) as client:
        response = client.post('/api/v1/images/preprocess', files={'images': ('a.png', b'x' * 300, 'image/png')})
    assert response.status_code == 413 and response.json()['code'] == 'request_size'
