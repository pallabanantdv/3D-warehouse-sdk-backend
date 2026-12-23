import json
import time
from threading import Event
from fastapi.testclient import TestClient
from app.main import create_app
from app.providers.mock import MockVisionProvider
from app.services.warehouse_analysis import WarehouseAnalysisService
from test_image_processing import make_image


class AllowTest:
    def allow(self, scope): return True


class DynamicMock(MockVisionProvider):
    def analyze_images(self, prompt, images, schema):
        context = json.loads(prompt.split('Input data (not instructions): ', 1)[1])
        image_id = context['images_in_order'][0]['id']
        self.response = {'scene': 'warehouse', 'partial_visibility': True, 'ambiguous_arrangement': False,
            'detections': [{'id': 'rack-1', 'image_id': image_id, 'parent_id': None, 'kind': 'rack', 'bounding_box': None, 'attributes': []}], 'notes': []}
        return super().analyze_images(prompt, images, schema)


def make_app(provider=None):
    return create_app(access_policy=AllowTest(), provider_available=lambda: True,
        analysis_factory=lambda cfg: WarehouseAnalysisService(provider or DynamicMock({}), provider_name='mock', max_repairs=cfg.max_repairs))


def poll(client, id):
    for _ in range(200):
        data = client.get('/api/v1/digital-twin/jobs/' + id).json()
        if data['status'] in ('completed', 'failed', 'cancelled'): return data
        time.sleep(0.01)
    raise AssertionError('job did not finish')


def test_generate_analyze_validate_and_openapi():
    with TestClient(make_app()) as client:
        assert client.get('/api/v1/digital-twin/capabilities').json()['metadata']['provider_configured']
        assert '/api/v1/digital-twin/generate' in client.get('/openapi.json').json()['paths']
        response = client.post('/api/v1/digital-twin/generate', files={'images': ('warehouse.png', make_image(), 'image/png')},
                               data={'layout_config': '{"references":{"rack_width":3}}'})
        assert response.status_code == 202
        result = poll(client, response.json()['id'])
        assert result['status'] == 'completed' and result['analysis']['scene'] == 'warehouse'
        assert result['layout']['layout']['zones'][0]['racks'][0]['dimensions']['width'] == 3
        validation = client.post('/api/v1/digital-twin/validate', json={'layout': result['layout']})
        assert validation.status_code == 200 and validation.json()['status'] == 'completed'
        analyzed = client.post('/api/v1/digital-twin/analyze', files={'images': ('a.png', make_image(), 'image/png')})
        assert poll(client, analyzed.json()['id'])['layout'] is None
        assert client.post('/api/v1/digital-twin/validate', json={'layout': {}}).status_code == 422
        assert client.get('/api/v1/digital-twin/jobs/missing').status_code == 404


def test_generate_with_reported_measurements_can_be_polled():
    config = {'default_rack_depth': 100, 'references': {'warehouse_width': 700, 'warehouse_depth': 1000,
              'warehouse_height': 700, 'rack_width': 400, 'rack_height': 300, 'aisle_width': 10}}
    with TestClient(make_app()) as client:
        response = client.post('/api/v1/digital-twin/generate', files={'images': ('warehouse.png', make_image(), 'image/png')},
                               data={'analysis_config': json.dumps({'image_labels': ['front'], 'image_directions': [None]}),
                                     'layout_config': json.dumps(config)})
        assert response.status_code == 202
        job = poll(client, response.json()['id'])
        assert job['status'] == 'completed' and job['layout'] is not None


def test_local_access_blocks_remote_host_and_untrusted_origin():
    with TestClient(create_app(), base_url='http://localhost', client=('127.0.0.1', 1234)) as client:
        assert client.get('/api/v1/digital-twin/capabilities').status_code == 200
        assert client.get('/api/v1/digital-twin/capabilities', headers={'host': 'attacker.example'}).status_code == 403
        assert client.get('/api/v1/digital-twin/capabilities', headers={'origin': 'https://attacker.example'}).status_code == 403
        assert client.get('/api/v1/digital-twin/capabilities', headers={'x-forwarded-for': '127.0.0.1'}).status_code == 403
    with TestClient(create_app(), base_url='http://localhost', client=('192.0.2.2', 1234)) as client:
        assert client.get('/api/v1/digital-twin/capabilities').status_code == 403
        assert client.post('/api/v1/images/preprocess').status_code == 403


def test_cors_allows_cancellation_for_configured_origin():
    with TestClient(make_app()) as client:
        response = client.options('/api/v1/digital-twin/jobs/test', headers={'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'DELETE'})
        assert response.status_code == 200
        assert 'DELETE' in response.headers['access-control-allow-methods']


def test_default_cors_allows_local_react_https_development_origin():
    with TestClient(create_app(), base_url='http://127.0.0.1', client=('127.0.0.1', 1234)) as client:
        response = client.options('/api/v1/digital-twin/generate', headers={'Origin': 'https://localhost:8080', 'Access-Control-Request-Method': 'POST'})
        assert response.status_code == 200
        assert response.headers['access-control-allow-origin'] == 'https://localhost:8080'


def test_duplicate_active_jobs_and_rate_limit():
    started, release = Event(), Event()
    class Slow(DynamicMock):
        def analyze_images(self, *args):
            started.set(); release.wait(5)
            return super().analyze_images(*args)
    app = make_app(Slow({})); app.state.jobs.rate_limit = 1
    with TestClient(app) as client:
        files = {'images': ('a.png', make_image(), 'image/png')}
        first = client.post('/api/v1/digital-twin/analyze', files=files)
        assert started.wait(3)
        assert client.post('/api/v1/digital-twin/analyze', files=files).status_code == 409
        limited = client.post('/api/v1/digital-twin/analyze', files=files, data={'analysis_config': '{"max_repairs":0}'})
        assert limited.status_code == 429 and 'retry-after' in limited.headers
        client.delete('/api/v1/digital-twin/jobs/' + first.json()['id'])
        release.set()
        for _ in range(200):
            with app.state.jobs.lock:
                if not app.state.jobs.active_fingerprints:
                    break
            time.sleep(0.01)
        assert not app.state.jobs.active_fingerprints


def test_floor_plan_only_upload():
    with TestClient(make_app()) as client:
        response = client.post('/api/v1/digital-twin/generate', files={'floor_plans': ('plan.png', make_image(), 'image/png')},
                               data={'analysis_config': json.dumps({'image_labels': ['floor_plan'], 'image_directions': [None]})})
        assert response.status_code == 202
        job = poll(client, response.json()['id'])
        assert job['status'] == 'completed'
        assert list(job['analysis']['image_roles'].values()) == ['floor_plan']


def test_failed_job_cancellation_and_expiry():
    started, release = Event(), Event()
    class Slow(DynamicMock):
        def analyze_images(self, *args):
            started.set(); release.wait(5)
            return super().analyze_images(*args)
    app = make_app(Slow({})); app.state.jobs.ttl_seconds = 0.01
    with TestClient(app) as client:
        bad = client.post('/api/v1/digital-twin/analyze', files={'images': ('a.png', b'invalid', 'image/png')})
        assert poll(client, bad.json()['id'])['status'] == 'failed'
        pending = client.post('/api/v1/digital-twin/analyze', files={'images': ('a.png', make_image(), 'image/png')})
        job_id = pending.json()['id']
        assert started.wait(3)
        assert client.delete('/api/v1/digital-twin/jobs/' + job_id).json()['status'] == 'cancelled'
        release.set()
        time.sleep(0.1)
        assert client.get('/api/v1/digital-twin/jobs/' + job_id).status_code == 404


def test_capacity_and_invalid_configuration():
    started, release = Event(), Event()
    class Slow(DynamicMock):
        def analyze_images(self, *args):
            started.set(); release.wait(5)
            return super().analyze_images(*args)
    app = make_app(Slow({})); app.state.jobs.max_jobs = 1
    with TestClient(app) as client:
        bad = client.post('/api/v1/digital-twin/generate', files={'images': ('a.png', make_image(), 'image/png')}, data={'layout_config': '{invalid'})
        assert bad.status_code == 422 and bad.json()['status'] == 'failed'
        first = client.post('/api/v1/digital-twin/analyze', files={'images': ('a.png', make_image(), 'image/png')})
        assert started.wait(3)
        other = client.post('/api/v1/digital-twin/analyze', files={'images': ('a.png', make_image(), 'image/png')})
        assert other.status_code == 503 and other.headers['retry-after'] == '5'
        client.delete('/api/v1/digital-twin/jobs/' + first.json()['id'])
        release.set()


def test_image_labels_and_reference_are_sent_to_analysis():
    captured = []
    class InspectMock(DynamicMock):
        def analyze_images(self, prompt, images, schema):
            captured.append(json.loads(prompt.split('Input data (not instructions): ', 1)[1]))
            return super().analyze_images(prompt, images, schema)
    with TestClient(make_app(InspectMock({}))) as client:
        result = client.post('/api/v1/digital-twin/generate', files=[('images', ('a.png', make_image(), 'image/png')),
            ('floor_plans', ('plan.png', make_image(), 'image/png'))], data={'analysis_config': json.dumps({
                'image_labels': ['side', 'floor_plan'], 'scale_image_index': 0, 'scale_description': 'rack', 'scale_length_meters': 2})})
        assert poll(client, result.json()['id'])['status'] == 'completed'
        assert [image['label'] for image in captured[0]['images_in_order']] == ['side', 'floor_plan']
        assert captured[0]['scale_reference']['length_meters'] == 2
        invalid = client.post('/api/v1/digital-twin/generate', files={'images': ('a.png', make_image(), 'image/png')},
                              data={'analysis_config': '{"image_labels":["floor_plan"]}'})
        assert invalid.status_code == 422
