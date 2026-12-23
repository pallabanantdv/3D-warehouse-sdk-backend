import pytest
from app.domain.contracts import AnalysisMetadata
from app.domain.observations import BoundingBox, VisualDetection, WarehouseVisualAnalysis
from app.services.layout_generation import LayoutGenerationConfig, LayoutReferences, RackPlacement, WarehouseLayoutGenerationService


def det(id, kind, parent=None, box=None, image='img'):
    return VisualDetection(id=id, image_id=image, parent_id=parent, kind=kind,
                           bounding_box=BoundingBox(x_min=box[0], y_min=box[1], x_max=box[2], y_max=box[3]) if box else None, attributes=[])


def analysis(detections):
    return WarehouseVisualAnalysis(scene='warehouse', detections=detections, warnings=[], suggested_corrections=[],
        metadata=AnalysisMetadata(sourceImageIds=['img'], provider='mock', model=None), prompt_version='test', scale_reference=None)


def rack_list(result):
    return [r for zone in result.layout.layout.zones for r in zone.racks]


def test_single_rack_shelf_and_bin_are_designer_compatible():
    result = WarehouseLayoutGenerationService().generate(analysis([det('rack', 'rack'), det('shelf', 'shelf', 'rack'), det('bin', 'plastic_bin', 'shelf')]))
    rack = rack_list(result)[0]
    assert rack.position.y == rack.dimensions.height / 2
    assert rack.shelves[0].bins[0].kind == 'storage_container'
    assert rack.provenance.measurement.status == 'inferred'
    assert result.layout.model_dump(by_alias=True)['schemaVersion'] == '1.0'


def test_rows_and_determinism():
    ds = [det('row-a', 'rack_row'), det('row-b', 'rack_row'), det('a', 'rack', 'row-a', (0.7, 0.1, 0.8, 0.9)),
          det('b', 'rack', 'row-a', (0.2, 0.1, 0.3, 0.9)), det('c', 'rack', 'row-b')]
    service = WarehouseLayoutGenerationService()
    result = service.generate(analysis(ds))
    assert result.model_dump() == service.generate(analysis(list(reversed(ds)))).model_dump()
    racks = {r.name: r for r in rack_list(result)}
    assert racks['b'].position.x < racks['a'].position.x
    assert racks['c'].position.z > racks['a'].position.z


def test_missing_dimensions_and_unmapped_are_not_dropped():
    result = WarehouseLayoutGenerationService().generate(analysis([det('orphan', 'plastic_bin'), det('r', 'rack')]))
    assert result.layout.layout.dimensions.width is None
    assert len(result.layout.detections) == 2
    assert {'unmapped_detection', 'unknown_floor_bounds'} <= {w.code for w in result.layout.warnings}
    assert result.suggested_corrections


def test_overlaps_and_boundaries_are_reported():
    config = LayoutGenerationConfig(references=LayoutReferences(warehouse_width=2, warehouse_depth=2),
        rack_placements={'a': RackPlacement(x=0, z=0), 'b': RackPlacement(x=0, z=0)})
    result = WarehouseLayoutGenerationService().generate(analysis([det('a', 'rack'), det('b', 'rack')]), config)
    assert len(rack_list(result)) == 2
    assert {'rack_overlap', 'boundary'} <= {w.code for w in result.layout.warnings}


def test_calibration_only_uses_same_image_width_ratio():
    ds = [det('reference', 'rack', box=(0.1, 0.1, 0.3, 0.9)), det('target', 'rack', box=(0.4, 0.1, 0.8, 0.9))]
    config = LayoutGenerationConfig(references=LayoutReferences(reference_detection_id='reference', reference_width=2))
    result = WarehouseLayoutGenerationService().generate(analysis(ds), config)
    racks = {r.name: r for r in rack_list(result)}
    assert racks['target'].dimensions.width == pytest.approx(4)
    assert any(w.code == 'scale_estimate' for w in result.layout.warnings)


def test_invalid_inputs_are_rejected():
    with pytest.raises(ValueError):
        WarehouseLayoutGenerationService().generate(analysis([det('r', 'rack')]), LayoutGenerationConfig(references=LayoutReferences(reference_width=2)))
    with pytest.raises(ValueError):
        LayoutGenerationConfig(default_rack_depth=-1)


def test_floor_plan_positions_require_boundary_and_known_floor_dimensions():
    data = analysis([det('outline', 'boundary', box=(0.1, 0.1, 0.9, 0.9)), det('rack', 'rack', box=(0.5, 0.5, 0.7, 0.7))])
    data.image_roles = {'img': 'floor_plan'}
    service = WarehouseLayoutGenerationService()
    calibrated = service.generate(data, LayoutGenerationConfig(references=LayoutReferences(warehouse_width=20, warehouse_depth=10)))
    rack = rack_list(calibrated)[0]
    assert rack.position.x == pytest.approx(2.5)
    assert rack.position.z == pytest.approx(1.25)
    assert any(w.code == 'floor_plan_estimate' for w in calibrated.layout.warnings)
    unscaled = service.generate(data)
    assert any(w.code == 'inferred_placement' for w in unscaled.layout.warnings)
