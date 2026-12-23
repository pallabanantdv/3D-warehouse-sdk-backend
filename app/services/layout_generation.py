"""Deterministic schematic layout generation; no renderer or framework dependency."""
from hashlib import sha256
from math import cos, sin, pi
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.contracts import WarehouseAnalysisResult, normalize_analysis
from app.domain.observations import VisionObservations, WarehouseVisualAnalysis


class LayoutReferences(BaseModel):
    model_config = ConfigDict(extra='forbid')
    warehouse_width: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    warehouse_depth: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    warehouse_height: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    rack_width: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    rack_height: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    aisle_width: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    reference_detection_id: str | None = None
    reference_width: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class RackPlacement(BaseModel):
    model_config = ConfigDict(extra='forbid')
    x: float = Field(allow_inf_nan=False)
    z: float = Field(allow_inf_nan=False)
    yaw: float = Field(default=0, allow_inf_nan=False)


class LayoutGenerationConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    strategy: Literal['image_derived', 'automatic'] = 'image_derived'
    racks_per_row: int = Field(default=4, ge=1, le=100)
    default_rack_width: float = Field(default=2.4, gt=0, allow_inf_nan=False)
    default_rack_height: float = Field(default=2.4, gt=0, allow_inf_nan=False)
    default_rack_depth: float = Field(default=1.2, gt=0, allow_inf_nan=False)
    default_aisle_width: float = Field(default=3, gt=0, allow_inf_nan=False)
    rack_gap: float = Field(default=0.5, gt=0, allow_inf_nan=False)
    zone_name: str = Field(default='Unassigned', min_length=1, max_length=100)
    references: LayoutReferences = Field(default_factory=LayoutReferences)
    rack_placements: dict[str, RackPlacement] = Field(default_factory=dict)
    max_entities: int = Field(default=10000, ge=1, le=50000)


class LayoutGenerationResult(BaseModel):
    layout: WarehouseAnalysisResult
    suggested_corrections: list[str]


def _id(kind: str, *parts: str) -> str:
    return 'draft:' + kind + ':' + sha256('\0'.join(parts).encode()).hexdigest()[:24]


def _pose(x=0.0, y=0.0, z=0.0):
    return {'x': x, 'y': y, 'z': z}


def _entity(identifier, parent, name, image_ids, position=None, dimensions=None, yaw=0.0, note='Schematic inferred placement and dimensions; not surveyed.'):
    return {'id': identifier, 'parentId': parent, 'name': name, 'position': position,
            'rotation': _pose(y=yaw), 'dimensions': dimensions, 'appearance': None,
            'provenance': {'sourceImageIds': image_ids, 'measurement': {'status': 'inferred', 'note': note}, 'confidence': None}}


def _overlap(a, b):
    # Separating axis test for rotated rack footprints.
    for angle in (a[4], a[4] + pi / 2, b[4], b[4] + pi / 2):
        axis = (cos(angle), sin(angle))
        distance = abs((b[0] - a[0]) * axis[0] + (b[1] - a[1]) * axis[1])
        def radius(rect):
            c, s = cos(rect[4]), sin(rect[4])
            return rect[2] / 2 * abs(axis[0] * c - axis[1] * s) + rect[3] / 2 * abs(axis[0] * s + axis[1] * c)
        if distance >= radius(a) + radius(b) - 1e-9:
            return False
    return True


class WarehouseLayoutGenerationService:
    def generate(self, analysis: WarehouseVisualAnalysis, config: LayoutGenerationConfig | None = None) -> LayoutGenerationResult:
        config = config or LayoutGenerationConfig()
        analysis = WarehouseVisualAnalysis.model_validate(analysis.model_dump(by_alias=True))
        VisionObservations.model_validate({'scene': analysis.scene, 'partial_visibility': False, 'ambiguous_arrangement': False,
                                           'detections': [d.model_dump() for d in analysis.detections], 'notes': []})
        if analysis.scene in ('refused', 'non_warehouse'):
            raise ValueError('Cannot generate a layout from a refused or non-warehouse analysis')
        images = set(analysis.metadata.source_image_ids)
        if any(d.image_id not in images for d in analysis.detections):
            raise ValueError('Detection image does not exist in analysis metadata')
        detections = sorted(analysis.detections, key=lambda d: d.id)
        by_id = {d.id: d for d in detections}
        refs = config.references
        if bool(refs.reference_detection_id) != bool(refs.reference_width):
            raise ValueError('Reference detection and its known width must be supplied together')
        reference = by_id.get(refs.reference_detection_id) if refs.reference_detection_id else None
        if refs.reference_detection_id and (reference is None or reference.bounding_box is None):
            raise ValueError('Reference detection must have a bounding box')
        if set(config.rack_placements) - {d.id for d in detections if d.kind == 'rack'}:
            raise ValueError('Rack placement references an unknown rack')

        root_id = _id('warehouse', *sorted(images))
        source = sorted(images)
        warnings = [{'code': 'schematic', 'message': 'Positions and dimensions are estimates or visual defaults, not a survey.', 'entityId': None}]
        warnings.extend({'code': w.code, 'message': w.message, 'entityId': None} for w in analysis.warnings)
        corrections = list(analysis.suggested_corrections)
        mapping = {}
        def warn(code, message, entity_id=None):
            warnings.append({'code': code, 'message': message, 'entityId': entity_id})
        root = _entity(root_id, None, 'Warehouse draft', source, _pose(), None)
        root['zones'] = []
        zone_detected = [d for d in detections if d.kind == 'zone']
        zones = {}
        for zone in zone_detected:
            zid = _id('zone', zone.image_id, zone.id); mapping[zone.id] = zid
            zones[zone.id] = _entity(zid, root_id, zone.id, [zone.image_id], _pose())
            zones[zone.id]['racks'] = []
        unassigned = _id('zone', 'unassigned', root_id)
        def get_zone(rack):
            current = rack
            while current.parent_id and current.parent_id in by_id:
                current = by_id[current.parent_id]
                if current.kind == 'zone': return zones[current.id]
            if '_unassigned' not in zones:
                zones['_unassigned'] = _entity(unassigned, root_id, config.zone_name, [], _pose())
                zones['_unassigned']['racks'] = []
            return zones['_unassigned']
        racks = [d for d in detections if d.kind == 'rack']
        # Source rack rows are grouping hints; other detections receive a deterministic fallback row.
        groups = {}
        for rack in racks:
            parent = by_id.get(rack.parent_id)
            key = (rack.image_id, parent.id if parent and parent.kind == 'rack_row' else '')
            groups.setdefault(key, []).append(rack)
        positions = []
        row_index = 0
        for key in sorted(groups):
            group = groups[key]
            group.sort(key=lambda r: ((r.bounding_box.x_min + r.bounding_box.x_max) / 2 if config.strategy == 'image_derived' and r.bounding_box else float('inf'), r.id))
            for index, rack in enumerate(group):
                zone = get_zone(rack); rid = _id('rack', rack.image_id, rack.id); mapping[rack.id] = rid
                width = refs.rack_width or config.default_rack_width
                if not refs.rack_width and reference and reference.image_id == rack.image_id and rack.bounding_box:
                    width = refs.reference_width * (rack.bounding_box.x_max - rack.bounding_box.x_min) / (reference.bounding_box.x_max - reference.bounding_box.x_min)
                    warn('scale_estimate', f'{rack.id}: image-plane width ratio ignores perspective and depth.', rid)
                height, depth = refs.rack_height or config.default_rack_height, config.default_rack_depth
                aisle = refs.aisle_width or config.default_aisle_width
                row = row_index + index // config.racks_per_row
                col = index % config.racks_per_row
                # Fixed pitch uses the largest configured/default width; scaled racks may overlap and are reported.
                x = col * (max(config.default_rack_width, refs.rack_width or 0) + config.rack_gap)
                z = row * (config.default_rack_depth + aisle)
                yaw = 0.0
                orientation = next((a.value.lower().strip() for a in rack.attributes if a.name.lower() == 'orientation' and a.value and a.status != 'unknown'), '')
                if orientation in ('perpendicular', 'sideways'): yaw = pi / 2
                if orientation and orientation not in ('perpendicular', 'sideways', 'parallel', 'front', 'front-facing'):
                    warn('unknown_orientation', f'{rack.id}: orientation could not be normalized.', rid)
                if rack.id in config.rack_placements:
                    placement = config.rack_placements[rack.id]; x, z, yaw = placement.x, placement.z, (placement.yaw + pi) % (2*pi) - pi
                elif (config.strategy == 'image_derived' and analysis.image_roles.get(rack.image_id) == 'floor_plan'
                      and refs.warehouse_width and refs.warehouse_depth and rack.bounding_box):
                    boundaries = [d for d in detections if d.image_id == rack.image_id and d.kind == 'boundary' and d.bounding_box]
                    if len(boundaries) == 1:
                        boundary, box = boundaries[0].bounding_box, rack.bounding_box
                        cx, cz = (box.x_min + box.x_max) / 2, (box.y_min + box.y_max) / 2
                        if boundary.x_min <= cx <= boundary.x_max and boundary.y_min <= cz <= boundary.y_max:
                            x = ((cx - boundary.x_min) / (boundary.x_max - boundary.x_min) - .5) * refs.warehouse_width
                            z = ((cz - boundary.y_min) / (boundary.y_max - boundary.y_min) - .5) * refs.warehouse_depth
                            warn('floor_plan_estimate', f'{rack.id}: estimated from the plan boundary and supplied floor dimensions; verify alignment and scale.', rid)
                        else:
                            warn('inferred_placement', f'{rack.id}: footprint is outside the plan boundary; using schematic placement.', rid)
                    else:
                        warn('inferred_placement', f'{rack.id}: a unique plan boundary is required; using schematic placement.', rid)
                else:
                    warn('inferred_placement', f'{rack.id}: row and position are schematic.', rid)
                entity = _entity(rid, zone['id'], rack.id, [rack.image_id], _pose(x, height/2, z), {'width': width, 'height': height, 'depth': depth}, yaw)
                entity['shelves'] = []
                children = [d for d in detections if d.parent_id == rack.id and d.kind == 'shelf']
                children.sort(key=lambda s: (-(s.bounding_box.y_min + s.bounding_box.y_max)/2 if s.bounding_box else float('inf'), s.id))
                direct = [d for d in detections if d.parent_id == rack.id and d.kind in ('compartment', 'plastic_bin')]
                if direct:
                    children.append(None)
                for level, shelf in enumerate(children):
                    sid = _id('shelf', rack.image_id, shelf.id if shelf else rack.id + ':unassigned')
                    if shelf: mapping[shelf.id] = sid
                    else: warn('inferred_shelf', f'{rack.id}: direct containers assigned to an inferred shelf.', sid)
                    slot_h = height / len(children)
                    se = _entity(sid, rid, shelf.id if shelf else 'Unassigned shelf', [rack.image_id], _pose(0, -height/2 + (level + 0.5) * slot_h, 0), {'width': width * 0.9, 'height': slot_h * 0.9, 'depth': depth * 0.9})
                    se['level'], se['bins'] = level, []
                    candidates = direct if shelf is None else [d for d in detections if d.parent_id == shelf.id and d.kind in ('compartment', 'plastic_bin')]
                    for j, bin_ in enumerate(sorted(candidates, key=lambda d: d.id)):
                        bid = _id('bin', bin_.image_id, bin_.id); mapping[bin_.id] = bid
                        bw = width * 0.8 / len(candidates)
                        be = _entity(bid, sid, bin_.id, [bin_.image_id], _pose(-width*0.4 + bw*(j+0.5), 0, 0), {'width': bw * 0.9, 'height': slot_h * 0.5, 'depth': depth * 0.6})
                        be['kind'] = 'storage_container' if bin_.kind == 'plastic_bin' else 'unclassified'
                        se['bins'].append(be)
                    entity['shelves'].append(se)
                    # Validate generated child geometry without deleting or moving conflicts.
                    sp, sd = se['position'], se['dimensions']
                    if (abs(sp['y']) + sd['height']/2 > height/2 + 1e-9 or sd['width'] > width or sd['depth'] > depth):
                        warn('shelf_clearance', 'Shelf exceeds rack clearance.', sid); corrections.append(f'Adjust shelf {sid}.')
                    for k, first in enumerate(se['bins']):
                        bp, bd = first['position'], first['dimensions']
                        if (abs(bp['x']) + bd['width']/2 > sd['width']/2 + 1e-9 or abs(bp['y']) + bd['height']/2 > sd['height']/2 + 1e-9 or abs(bp['z']) + bd['depth']/2 > sd['depth']/2 + 1e-9):
                            warn('bin_clearance', 'Container exceeds shelf clearance.', first['id']); corrections.append(f'Adjust container {first["id"]}.')
                        for second in se['bins'][k+1:]:
                            p2, d2 = second['position'], second['dimensions']
                            if all(abs(bp[axis]-p2[axis]) < (bd[dim]+d2[dim])/2 - 1e-9 for axis, dim in (('x','width'), ('y','height'), ('z','depth'))):
                                warn('bin_overlap', 'Containers overlap; reposition manually.', first['id']); corrections.append(f'Adjust container {first["id"]}.')
                zone['racks'].append(entity)
                positions.append((x, z, width, depth, yaw, rid, height))
            row_index += max(1, (len(group) + config.racks_per_row - 1) // config.racks_per_row)
        root['zones'] = list(zones.values())
        for i, rack in enumerate(positions):
            for other in positions[i+1:]:
                if _overlap(rack, other):
                    warn('rack_overlap', 'Racks overlap; reposition them manually.', rack[5]); corrections.append(f'Reposition {rack[5]} and {other[5]}.')
            # Coordinates are relative to the floor centre; user dimensions describe the boundary.
            half_x = (abs(cos(rack[4]))*rack[2] + abs(sin(rack[4]))*rack[3])/2
            half_z = (abs(sin(rack[4]))*rack[2] + abs(cos(rack[4]))*rack[3])/2
            if ((refs.warehouse_width and abs(rack[0])+half_x > refs.warehouse_width/2) or
                (refs.warehouse_depth and abs(rack[1])+half_z > refs.warehouse_depth/2) or
                (refs.warehouse_height and rack[6] > refs.warehouse_height)):
                warn('boundary', 'Rack extends outside supplied warehouse bounds.', rack[5]); corrections.append(f'Check warehouse bounds and {rack[5]}.')
        root['dimensions'] = {'width': refs.warehouse_width, 'height': refs.warehouse_height, 'depth': refs.warehouse_depth}
        if not refs.warehouse_width or not refs.warehouse_depth:
            warn('unknown_floor_bounds', 'Warehouse floor bounds are unknown; the SDK will infer a visual floor.')
        for d in detections:
            if d.kind in ('shelf', 'compartment', 'plastic_bin') and d.id not in mapping:
                warn('unmapped_detection', f'{d.id}: no supported parent; retained as a detection for manual placement.')
                corrections.append(f'Place detection {d.id} manually.')
        records = [{'id': _id('detection', d.image_id, d.id), 'imageId': d.image_id, 'entityId': mapping.get(d.id), 'label': d.kind, 'confidence': None} for d in detections]
        result = WarehouseAnalysisResult.model_validate({'schemaVersion': '1.0', 'units': 'm', 'coordinateSystem': 'x_z_floor_y_up',
            'layout': root, 'detections': records, 'metadata': analysis.metadata.model_dump(by_alias=True), 'warnings': warnings})
        return LayoutGenerationResult(layout=normalize_analysis(result, config.max_entities), suggested_corrections=list(dict.fromkeys(corrections)))
