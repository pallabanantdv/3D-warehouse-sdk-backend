from dataclasses import replace
from types import SimpleNamespace
import json
import pytest
from app.domain.observations import ScaleReference
from app.providers.base import ProviderError
from app.providers.gemini import GeminiVisionProvider
from app.providers.mock import MockVisionProvider
from app.core.config import Settings
from app.services.image_processing import ImageLimits, ImageProcessor, InputImage
from app.services.warehouse_analysis import AnalysisError, WarehouseAnalysisService
from test_image_processing import make_image


def image():
    return ImageProcessor(ImageLimits()).process([InputImage(make_image())])[0]


def response(image_id):
    return {'scene': 'warehouse', 'partial_visibility': True, 'ambiguous_arrangement': True,
            'detections': [{'id': 'rack1', 'image_id': image_id, 'parent_id': None, 'kind': 'rack',
                'bounding_box': {'x_min': 0.1, 'y_min': 0.2, 'x_max': 0.8, 'y_max': 0.9},
                'attributes': [{'name': 'color', 'value': 'blue', 'status': 'observed'},
                               {'name': 'depth', 'value': None, 'status': 'unknown'}]}], 'notes': []}


def test_mock_analysis_and_reference():
    img = image()
    reference = ScaleReference(image_id=img.id, description='known rack', length_meters=2)
    result = WarehouseAnalysisService(MockVisionProvider(response(img.id)), provider_name='mock').analyze([img], reference)
    assert result.detections[0].attributes[0].status == 'observed'
    assert result.detections[0].attributes[1].value is None
    assert result.metadata.source_image_ids == [img.id]
    assert {'partial_visibility', 'ambiguous_arrangement', 'scale_limitations'} <= {w.code for w in result.warnings}


@pytest.mark.parametrize('scene', ['non_warehouse', 'refused', 'uncertain'])
def test_scene_status(scene):
    img = image()
    payload = response(img.id); payload.update(scene=scene, detections=[])
    result = WarehouseAnalysisService(MockVisionProvider(payload)).analyze([img])
    assert result.scene == scene and result.detections == []


@pytest.mark.parametrize('mutation', ['duplicate', 'parent', 'kind', 'image', 'bbox', 'missing'])
def test_invalid_output_is_bounded(mutation):
    img = image(); payload = response(img.id); detection = payload['detections'][0]
    if mutation == 'duplicate': payload['detections'].append(detection.copy())
    if mutation == 'parent': detection['parent_id'] = 'missing'
    if mutation == 'kind': detection['kind'] = 'forklift'
    if mutation == 'image': detection['image_id'] = 'other'
    if mutation == 'bbox': detection['bounding_box']['x_max'] = 2
    if mutation == 'missing': del detection['attributes']
    class CountingMock(MockVisionProvider):
        calls = 0
        def analyze_images(self, *args):
            self.calls += 1
            return super().analyze_images(*args)
    provider = CountingMock(payload)
    with pytest.raises(AnalysisError) as caught:
        WarehouseAnalysisService(provider, max_repairs=1).analyze([img])
    assert caught.value.code == 'invalid_response' and provider.calls == 2


def test_repair_and_provider_errors():
    img = image()
    class SequenceProvider(MockVisionProvider):
        calls = 0
        def analyze_images(self, prompt, images, schema):
            self.calls += 1
            if self.calls == 1: raise ProviderError('invalid_response', 'invalid')
            assert 'previous response' in prompt
            return super().analyze_images(prompt, images, schema)
    provider = SequenceProvider(response(img.id))
    assert WarehouseAnalysisService(provider).analyze([img]).scene == 'warehouse'
    assert provider.calls == 2
    class Quota(SequenceProvider):
        def analyze_images(self, *args):
            self.calls += 1
            raise ProviderError('quota_or_rate_limit', 'secret')
    quota = Quota({})
    with pytest.raises(AnalysisError) as caught:
        WarehouseAnalysisService(quota).analyze([img])
    assert caught.value.code == 'quota_or_rate_limit' and quota.calls == 1 and 'secret' not in str(caught.value)


def test_gemini_empty_invalid_json_and_refusal():
    img = image()
    for text in ('', '{broken'):
        fake = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=text)))
        provider = GeminiVisionProvider(Settings(_env_file=None, gemini_api_key='key', ai_max_retries=0), client=fake)
        with pytest.raises(AnalysisError) as caught:
            WarehouseAnalysisService(provider, max_repairs=0).analyze([img])
        assert caught.value.code == 'invalid_response'
    fake = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(prompt_feedback=SimpleNamespace(block_reason='SAFETY'))))
    provider = GeminiVisionProvider(Settings(_env_file=None, gemini_api_key='key'), client=fake)
    with pytest.raises(AnalysisError) as caught:
        WarehouseAnalysisService(provider).analyze([img])
    assert caught.value.code == 'refused'


def test_unknown_scale_and_multiple_images():
    img = image(); second = replace(image(), role='floor_plan')
    payload = response(img.id)
    result = WarehouseAnalysisService(MockVisionProvider(payload)).analyze([img, second])
    assert result.scale_reference is None and result.metadata.source_image_ids == [img.id, second.id]
    with pytest.raises(AnalysisError):
        WarehouseAnalysisService(MockVisionProvider(payload)).analyze([img], ScaleReference(image_id='wrong', description='a', length_meters=1))


def test_multiple_images_preserve_ambiguous_detections_and_report_conflicts():
    first, second = image(), image()
    payload = response(first.id)
    rack = payload['detections'][0]
    rack['attributes'] = [{'name': 'label', 'value': 'A1', 'status': 'observed'}, {'name': 'width', 'value': '2 m', 'status': 'observed'}]
    other = dict(rack, id='rack2', image_id=second.id, attributes=[{'name': 'label', 'value': 'A1', 'status': 'observed'}, {'name': 'width', 'value': '3 m', 'status': 'observed'}])
    duplicate = dict(rack, id='rack3')
    payload['detections'].extend([other, duplicate])
    result = WarehouseAnalysisService(MockVisionProvider(payload)).analyze([first, second], image_labels=['front', 'aisle'], image_directions=['north', None])
    assert len(result.detections) == 3
    assert {'cross_image_identity', 'possible_duplicate', 'conflicting_observations'} <= {w.code for w in result.warnings}
    assert result.image_roles[first.id] == 'warehouse'
