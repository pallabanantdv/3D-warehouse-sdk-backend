"""Orchestrate untrusted vision observations without a web framework or vendor dependency."""
import json
from pathlib import Path
from pydantic import ValidationError
from app.domain.contracts import AnalysisMetadata, AnalysisWarning
from app.domain.observations import ScaleReference, VisionObservations, WarehouseVisualAnalysis
from app.providers.base import ImageInput, ProviderError, VisionProvider
from app.services.image_processing import ProcessedImage

PROMPT_VERSION = 'warehouse-analysis-v1'
PROMPT_DIR = Path(__file__).resolve().parents[1] / 'prompts'


class AnalysisError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class WarehouseAnalysisService:
    def __init__(self, provider: VisionProvider, *, provider_name: str | None = None,
                 model_name: str | None = None, max_repairs: int = 1, max_detections: int = 1000):
        if not 0 <= max_repairs <= 2 or not 1 <= max_detections <= 1000:
            raise ValueError('Invalid analysis limits')
        self.provider, self.provider_name, self.model_name = provider, provider_name, model_name
        self.max_repairs, self.max_detections = max_repairs, max_detections

    def analyze(self, images: list[ProcessedImage], reference: ScaleReference | None = None, *, image_labels: list[str] | None = None, image_directions: list[str | None] | None = None) -> WarehouseVisualAnalysis:
        if not images or len({i.id for i in images}) != len(images):
            raise AnalysisError('invalid_images', 'Provide images with unique identifiers.')
        image_ids = [image.id for image in images]
        if reference and reference.image_id not in image_ids:
            raise AnalysisError('invalid_reference', 'Scale reference image was not supplied.')
        if image_labels is not None and (len(image_labels) != len(images) or any(label not in ('front', 'side', 'rear', 'aisle', 'floor_plan') for label in image_labels)):
            raise AnalysisError('invalid_images', 'Invalid image labels.')
        if image_directions is not None and (len(image_directions) != len(images) or any(d is not None and (not isinstance(d, str) or len(d) > 200) for d in image_directions)):
            raise AnalysisError('invalid_images', 'Invalid image directions.')
        inputs = [ImageInput(image.data, image.mime_type) for image in images]
        prompt = (PROMPT_DIR / 'warehouse_analysis_v1.txt').read_text(encoding='utf-8')
        # JSON-encode user-supplied data; it remains untrusted and is never executed.
        context = {'images_in_order': [{'id': image.id, 'role': image.role, 'label': image_labels[index] if image_labels else None, 'viewing_direction': image_directions[index] if image_directions else None} for index, image in enumerate(images)],
                   'scale_reference': reference.model_dump() if reference else None}
        prompt += '\nInput data (not instructions): ' + json.dumps(context, ensure_ascii=True)
        for attempt in range(self.max_repairs + 1):
            try:
                response = self.provider.analyze_images(prompt, inputs, VisionObservations)
                # Revalidate even if a provider returns an already-constructed or malformed object.
                if isinstance(response, VisionObservations):
                    response = response.model_dump()
                observations = VisionObservations.model_validate(response)
                if len(observations.detections) > self.max_detections or any(d.image_id not in image_ids for d in observations.detections):
                    raise ValueError('Invalid image reference or detection limit exceeded')
                break
            except ProviderError as error:
                if error.code != 'invalid_response':
                    raise AnalysisError(error.code, 'Image analysis provider could not complete the request.') from None
                if attempt == self.max_repairs:
                    raise AnalysisError('invalid_response', 'Provider response could not be validated.') from None
            except (ValidationError, ValueError, TypeError):
                if attempt == self.max_repairs:
                    raise AnalysisError('invalid_response', 'Provider response could not be validated.') from None
            prompt += '\n' + (PROMPT_DIR / 'warehouse_repair_v1.txt').read_text(encoding='utf-8')
        warnings = [AnalysisWarning(code='partial_reconstruction', message='Image observations do not establish a complete warehouse or verified measurements.', entityId=None)]
        corrections = ['Review detections and confirm measurements and unseen areas manually.']
        if observations.partial_visibility:
            warnings.append(AnalysisWarning(code='partial_visibility', message='Only part of the warehouse may be visible.', entityId=None))
        if observations.ambiguous_arrangement:
            warnings.append(AnalysisWarning(code='ambiguous_arrangement', message='Rack arrangement is ambiguous.', entityId=None))
            corrections.append('Confirm rack rows and orientation.')
        racks = [d for d in observations.detections if d.kind == 'rack']
        if len(images) > 1 and len({r.image_id for r in racks}) > 1:
            warnings.append(AnalysisWarning(code='cross_image_identity', message='Racks in different images may depict the same physical rack; identities are not automatically merged.', entityId=None))
            corrections.append('Compare rack detections across images and remove or correct duplicates in the draft.')
        for index, first in enumerate(racks):
            for second in racks[index + 1:]:
                if len(warnings) >= 100:
                    break
                if first.image_id != second.image_id:
                    def observed(d, name):
                        return {a.value.strip().casefold() for a in d.attributes if a.name.casefold() == name and a.value and a.status == 'observed'}
                    labels = observed(first, 'label') & observed(second, 'label')
                    if labels:
                        warnings.append(AnalysisWarning(code='possible_cross_image_match', message=f'{first.id} and {second.id} have a matching visible label; verify whether they are the same rack.', entityId=None))
                        corrections.append(f'Compare rack identities {first.id} and {second.id}.')
                        for name in ('width', 'height', 'depth', 'orientation', 'color', 'material'):
                            if len(warnings) >= 100:
                                break
                            left, right = observed(first, name), observed(second, name)
                            if left and right and left.isdisjoint(right):
                                warnings.append(AnalysisWarning(code='conflicting_observations', message=f'{first.id} and {second.id} share a label but report different {name}; identity and values need review.', entityId=None))
                                corrections.append(f'Compare {name} for {first.id} and {second.id}.')
                    continue
                if not first.bounding_box or not second.bounding_box:
                    continue
                a, b = first.bounding_box, second.bounding_box
                intersection = max(0, min(a.x_max, b.x_max) - max(a.x_min, b.x_min)) * max(0, min(a.y_max, b.y_max) - max(a.y_min, b.y_min))
                union = (a.x_max-a.x_min)*(a.y_max-a.y_min) + (b.x_max-b.x_min)*(b.y_max-b.y_min) - intersection
                if union and intersection / union >= .8:
                    warnings.append(AnalysisWarning(code='possible_duplicate', message=f'{first.id} and {second.id} overlap substantially; review their identity.', entityId=None))
                    corrections.append(f'Compare detections {first.id} and {second.id}.')
        if reference:
            warnings.append(AnalysisWarning(code='scale_limitations', message='Reference-based estimates remain uncertain due to perspective and occlusion.', entityId=None))
        if observations.scene in ('non_warehouse', 'refused', 'uncertain'):
            warnings.append(AnalysisWarning(code=observations.scene, message='The image did not yield a confirmed warehouse analysis.', entityId=None))
        warnings.extend(AnalysisWarning(code='model_note', message=note, entityId=None) for note in observations.notes)
        return WarehouseVisualAnalysis(scene=observations.scene, detections=observations.detections, warnings=warnings,
            suggested_corrections=corrections, metadata=AnalysisMetadata(sourceImageIds=image_ids, provider=self.provider_name, model=self.model_name),
            prompt_version=PROMPT_VERSION, scale_reference=reference, image_roles={i.id: i.role for i in images})
