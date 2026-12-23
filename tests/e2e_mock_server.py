"""Explicit Playwright fixture server; never used by the production application."""
import json
import time

from app.main import create_app
from app.providers.mock import MockVisionProvider
from app.services.warehouse_analysis import WarehouseAnalysisService


class E2EProvider(MockVisionProvider):
    def analyze_images(self, prompt, images, schema):
        context = json.loads(prompt.split('Input data (not instructions): ', 1)[1])
        image_id = context['images_in_order'][0]['id']
        time.sleep(1)
        def detection(identifier, kind, parent=None):
            return {'id': identifier, 'image_id': image_id, 'parent_id': parent, 'kind': kind,
                    'bounding_box': None, 'attributes': []}
        self.response = {'scene': 'warehouse', 'partial_visibility': True, 'ambiguous_arrangement': False,
                         'detections': [detection('rack-a', 'rack'), detection('shelf-a', 'shelf', 'rack-a'),
                                        detection('bin-a', 'plastic_bin', 'shelf-a'), detection('rack-b', 'rack')], 'notes': []}
        return super().analyze_images(prompt, images, schema)


app = create_app(analysis_factory=lambda cfg: WarehouseAnalysisService(E2EProvider({}), provider_name='mock',
                 max_repairs=cfg.max_repairs), provider_available=lambda: True)
