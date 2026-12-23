import json
from pathlib import Path
import pytest
from pydantic import ValidationError
from app.domain.contracts import WarehouseAnalysisResult, normalize_analysis

FIXTURES = Path(__file__).resolve().parents[2] / 'warehouse-3d-sdk' / 'tests' / 'fixtures'

def load(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))

def test_shared_valid_fixture_and_limit():
    result = WarehouseAnalysisResult.model_validate(load('twin-valid.json'))
    assert normalize_analysis(result).layout.id == 'draft-warehouse'
    with pytest.raises(ValueError, match='Entity limit'):
        normalize_analysis(result, 2)
    assert WarehouseAnalysisResult.model_json_schema(by_alias=True)['properties']['schemaVersion']

def test_shared_invalid_and_hierarchy():
    with pytest.raises(ValidationError):
        WarehouseAnalysisResult.model_validate(load('twin-invalid.json'))
    value = load('twin-valid.json')
    value['layout']['zones'][0]['racks'][0]['id'] = 'zone-1'
    with pytest.raises(ValidationError):
        WarehouseAnalysisResult.model_validate(value)
    value = load('twin-valid.json')
    value['layout']['zones'][0]['racks'][0]['dimensions']['width'] = -1
    with pytest.raises(ValidationError):
        WarehouseAnalysisResult.model_validate(value)
