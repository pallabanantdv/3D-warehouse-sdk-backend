"""Image-space observations, separate from the physical layout contract."""
from typing import Annotated, Literal
from pydantic import Field, model_validator
from app.domain.contracts import AnalysisMetadata, AnalysisWarning, Contract, Identifier, Positive


class BoundingBox(Contract):
    """Normalized image coordinates, origin at top left."""
    x_min: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    y_min: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    x_max: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    y_max: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]

    @model_validator(mode='after')
    def ordered(self):
        if self.x_min >= self.x_max or self.y_min >= self.y_max:
            raise ValueError('Invalid bounding box')
        return self


class VisualAttribute(Contract):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    value: Annotated[str, Field(min_length=1, max_length=500)] | None
    status: Literal['observed', 'inferred', 'unknown']


class VisualDetection(Contract):
    id: Identifier
    image_id: Identifier
    parent_id: Identifier | None
    kind: Literal['floor', 'wall', 'boundary', 'zone', 'rack', 'rack_row', 'shelf', 'compartment', 'plastic_bin', 'pallet_position', 'carton', 'pallet', 'aisle', 'label']
    bounding_box: BoundingBox | None
    attributes: list[VisualAttribute] = Field(max_length=30)


class VisionObservations(Contract):
    scene: Literal['warehouse', 'uncertain', 'non_warehouse', 'refused']
    partial_visibility: bool
    ambiguous_arrangement: bool
    detections: list[VisualDetection] = Field(max_length=1000)
    notes: list[Annotated[str, Field(max_length=500)]] = Field(max_length=30)

    @model_validator(mode='after')
    def validate_relationships(self):
        by_id = {item.id: item for item in self.detections}
        if len(by_id) != len(self.detections):
            raise ValueError('Duplicate detection identifier')
        allowed_parents = {
            'rack_row': {'zone'}, 'rack': {'rack_row', 'zone'}, 'shelf': {'rack'},
            'compartment': {'rack', 'shelf'}, 'plastic_bin': {'compartment', 'shelf', 'rack'},
            'pallet_position': {'zone', 'rack', 'shelf'}, 'pallet': {'pallet_position', 'rack', 'shelf', 'zone'},
            'carton': {'compartment', 'shelf', 'rack', 'pallet', 'zone'},
            'label': {'rack', 'shelf', 'compartment', 'plastic_bin', 'pallet', 'carton', 'zone'},
            'aisle': {'zone'}, 'boundary': {'zone'}, 'wall': {'boundary', 'zone'},
            'floor': {'zone'}, 'zone': set(),
        }
        for item in self.detections:
            if item.parent_id is not None and item.parent_id in by_id and by_id[item.parent_id].kind not in allowed_parents[item.kind]:
                raise ValueError('Invalid detection parent type')
            seen = {item.id}
            parent = item.parent_id
            while parent is not None:
                if parent not in by_id or parent in seen:
                    raise ValueError('Invalid detection hierarchy')
                if by_id[parent].image_id != item.image_id:
                    raise ValueError('Detection parent must be from the same image')
                seen.add(parent)
                parent = by_id[parent].parent_id
        if self.scene in ('non_warehouse', 'refused') and self.detections:
            raise ValueError('Refused or non-warehouse scenes cannot contain detections')
        return self


class ScaleReference(Contract):
    image_id: Identifier
    description: Annotated[str, Field(min_length=1, max_length=200)]
    length_meters: Positive


class WarehouseVisualAnalysis(Contract):
    schema_version: Literal['1.0'] = '1.0'
    scene: Literal['warehouse', 'uncertain', 'non_warehouse', 'refused']
    detections: list[VisualDetection]
    warnings: list[AnalysisWarning]
    suggested_corrections: list[str]
    metadata: AnalysisMetadata
    prompt_version: str
    scale_reference: ScaleReference | None
    image_roles: dict[str, Literal['warehouse', 'floor_plan']] = Field(default_factory=dict)
