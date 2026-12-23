"""Versioned, transport-independent digital twin contract."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Number = Annotated[float, Field(allow_inf_nan=False, strict=True)]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]
Identifier = Annotated[str, Field(min_length=1, pattern=r"^\S(?:.*\S)?$")]

class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")

class Position3D(Contract):
    x: Number | None
    y: Number | None
    z: Number | None

class Rotation3D(Position3D):
    pass

class EntityDimensions(Contract):
    width: Positive | None
    height: Positive | None
    depth: Positive | None

class WarehouseDimensions(EntityDimensions):
    pass

class AppearanceConfiguration(Contract):
    color: str | None

class MeasurementSource(Contract):
    status: Literal['observed', 'inferred', 'user_confirmed', 'unknown']
    note: str | None

class EntityProvenance(Contract):
    source_image_ids: list[Identifier] = Field(alias='sourceImageIds')
    measurement: MeasurementSource
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)] | None

class Entity(Contract):
    id: Identifier
    parent_id: Identifier | None = Field(alias='parentId')
    name: str | None
    position: Position3D | None
    rotation: Rotation3D | None
    dimensions: EntityDimensions | None
    appearance: AppearanceConfiguration | None
    provenance: EntityProvenance

class WarehouseBin(Entity):
    kind: Literal['storage_container', 'unclassified']

class WarehouseShelf(Entity):
    level: Annotated[int, Field(ge=0, strict=True)]
    bins: list[WarehouseBin]

class WarehouseRack(Entity):
    shelves: list[WarehouseShelf]

class WarehouseZone(Entity):
    racks: list[WarehouseRack]

class WarehouseLayout(Entity):
    dimensions: WarehouseDimensions | None
    zones: list[WarehouseZone]

class ImageDetection(Contract):
    id: Identifier
    image_id: Identifier = Field(alias='imageId')
    entity_id: Identifier | None = Field(alias='entityId')
    label: str | None
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)] | None

class AnalysisWarning(Contract):
    code: Identifier
    message: str
    entity_id: Identifier | None = Field(alias='entityId')

class AnalysisMetadata(Contract):
    source_image_ids: list[Identifier] = Field(alias='sourceImageIds')
    provider: str | None
    model: str | None

class WarehouseAnalysisResult(Contract):
    schema_version: Literal['1.0'] = Field(alias='schemaVersion')
    units: Literal['m']
    coordinate_system: Literal['x_z_floor_y_up'] = Field(alias='coordinateSystem')
    layout: WarehouseLayout
    detections: list[ImageDetection]
    metadata: AnalysisMetadata
    warnings: list[AnalysisWarning]

    @model_validator(mode='after')
    def hierarchy(self):
        ids: set[str] = set()
        def visit(entity: Entity, parent: str | None):
            if entity.id in ids:
                raise ValueError('Duplicate entity identifier')
            if entity.parent_id != parent:
                raise ValueError('Invalid parent relationship')
            ids.add(entity.id)
            if not set(entity.provenance.source_image_ids).issubset(self.metadata.source_image_ids):
                raise ValueError('Unknown source image')
        visit(self.layout, None)
        for zone in self.layout.zones:
            visit(zone, self.layout.id)
            for rack in zone.racks:
                visit(rack, zone.id)
                levels = set()
                for shelf in rack.shelves:
                    visit(shelf, rack.id)
                    if shelf.level in levels:
                        raise ValueError('Duplicate shelf level')
                    levels.add(shelf.level)
                    for bin_ in shelf.bins:
                        visit(bin_, shelf.id)
        detection_ids: set[str] = set()
        for detection in self.detections:
            if detection.id in detection_ids or detection.image_id not in self.metadata.source_image_ids or (detection.entity_id is not None and detection.entity_id not in ids):
                raise ValueError('Invalid detection reference or duplicate detection ID')
            detection_ids.add(detection.id)
        if any(w.entity_id is not None and w.entity_id not in ids for w in self.warnings):
            raise ValueError('Invalid warning reference')
        return self

def normalize_analysis(result: WarehouseAnalysisResult, max_entities: int = 10000) -> WarehouseAnalysisResult:
    """Return a sorted copy, preserving draft IDs and coordinates."""
    if type(max_entities) is not int or max_entities < 1:
        raise ValueError('max_entities must be positive')
    result = result.model_copy(deep=True)
    count = 1
    result.layout.zones.sort(key=lambda x: x.id)
    for zone in result.layout.zones:
        count += 1
        zone.racks.sort(key=lambda x: x.id)
        for rack in zone.racks:
            count += 1
            rack.shelves.sort(key=lambda x: (x.level, x.id))
            for shelf in rack.shelves:
                count += 1 + len(shelf.bins)
                shelf.bins.sort(key=lambda x: x.id)
    if count > max_entities:
        raise ValueError('Entity limit exceeded')
    result.detections.sort(key=lambda x: x.id)
    return result
