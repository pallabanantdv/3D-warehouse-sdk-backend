"""Bounded local jobs, independent of HTTP; snapshots never contain image bytes."""
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from threading import RLock
from time import monotonic
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from app.domain.observations import ScaleReference, VisionObservations, WarehouseVisualAnalysis
from app.services.image_processing import ImageProcessingError, ImageProcessor
from app.services.layout_generation import LayoutGenerationConfig, WarehouseLayoutGenerationService
from app.services.warehouse_analysis import AnalysisError


class AnalysisConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_repairs: int = Field(default=1, ge=0, le=2)
    max_detections: int = Field(default=1000, ge=1, le=1000)
    scale_image_index: int | None = Field(default=None, ge=0)
    scale_description: str | None = Field(default=None, min_length=1, max_length=200)
    scale_length_meters: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    image_labels: list[Literal['front', 'side', 'rear', 'aisle', 'floor_plan']] | None = Field(default=None, max_length=30)
    image_directions: list[str | None] | None = Field(default=None, max_length=30)


def now():
    return datetime.now(timezone.utc).isoformat()


class JobCapacityError(Exception):
    pass


class JobRateLimitError(Exception):
    pass


class DuplicateJobError(Exception):
    pass


class InMemoryJobManager:
    def __init__(self, processor: ImageProcessor, analysis_factory, max_workers=2, max_jobs=20, ttl_seconds=900, rate_limit=20, rate_window_seconds=60):
        self.processor, self.analysis_factory = processor, analysis_factory
        self.max_jobs, self.ttl_seconds = max_jobs, ttl_seconds
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='twin-job')
        self.jobs, self.lock = {}, RLock()
        self.rate_limit, self.rate_window_seconds = rate_limit, rate_window_seconds
        self.submissions, self.active_fingerprints = deque(), set()

    def cleanup(self):
        with self.lock:
            for key, value in list(self.jobs.items()):
                if value.get('_finished') is not None and monotonic() - value['_finished'] >= self.ttl_seconds and not value.get('_running'):
                    del self.jobs[key]

    def submit(self, inputs, analysis_config, layout_config, generate):
        digest = sha256()
        for item in inputs:
            digest.update(len(item.data).to_bytes(8, 'big'))
            digest.update(item.data)
            digest.update(item.role.encode('utf-8'))
        digest.update(analysis_config.model_dump_json().encode('utf-8'))
        digest.update(layout_config.model_dump_json().encode('utf-8'))
        digest.update(b'generate' if generate else b'analyze')
        fingerprint = digest.digest()
        with self.lock:
            self.cleanup()
            current = monotonic()
            while self.submissions and current - self.submissions[0] >= self.rate_window_seconds:
                self.submissions.popleft()
            if len(self.jobs) >= self.max_jobs:
                raise JobCapacityError()
            if fingerprint in self.active_fingerprints:
                raise DuplicateJobError()
            if len(self.submissions) >= self.rate_limit:
                raise JobRateLimitError()
            self.submissions.append(current)
            self.active_fingerprints.add(fingerprint)
            job_id = str(uuid4())
            job = {'id': job_id, 'status': 'queued', 'analysis': None, 'layout': None, 'warnings': [], 'error': None,
                   'metadata': {'created_at': now(), 'updated_at': now(), 'operation': 'generate' if generate else 'analyze'}, '_running': True}
            self.jobs[job_id] = job
            job['_future'] = self.pool.submit(self._run, job_id, inputs, analysis_config, layout_config, generate, fingerprint)
            return self.snapshot(job_id)

    def snapshot(self, job_id):
        with self.lock:
            self.cleanup()
            job = self.jobs.get(job_id)
            if not job:
                return None
            return deepcopy({k: v for k, v in job.items() if not k.startswith('_')})

    def cancel(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job: return None
            if job['status'] not in ('completed', 'failed', 'cancelled'):
                job['status'] = 'cancelled'; job['metadata']['updated_at'] = now(); job['_finished'] = monotonic()
                # Keep cancelled queued jobs counted until the worker drains their
                # input from the executor queue; otherwise repeated cancellations
                # could accumulate unbounded queued image bytes.
            return self.snapshot(job_id)

    def _stage(self, job_id, stage):
        with self.lock:
            job = self.jobs[job_id]
            if job['status'] == 'cancelled': return False
            job['status'] = stage; job['metadata']['updated_at'] = now()
            return True

    def _run(self, job_id, inputs, analysis_config, layout_config, generate, fingerprint):
        try:
            if not self._stage(job_id, 'preprocessing'): return
            images = self.processor.process(inputs)
            inputs = None
            if not self._stage(job_id, 'analyzing'): return
            reference = None
            if analysis_config.scale_image_index is not None:
                if analysis_config.scale_image_index >= len(images) or not analysis_config.scale_description or not analysis_config.scale_length_meters:
                    raise ValueError('Invalid scale reference')
                reference = ScaleReference(image_id=images[analysis_config.scale_image_index].id, description=analysis_config.scale_description, length_meters=analysis_config.scale_length_meters)
            analysis = self.analysis_factory(analysis_config).analyze(images, reference, image_labels=analysis_config.image_labels, image_directions=analysis_config.image_directions)
            images = None
            if not self._stage(job_id, 'validating'): return
            analysis = WarehouseVisualAnalysis.model_validate(analysis.model_dump(by_alias=True))
            VisionObservations.model_validate({'scene': analysis.scene, 'partial_visibility': False, 'ambiguous_arrangement': False,
                                               'detections': [item.model_dump() for item in analysis.detections], 'notes': []})
            if generate and not self._stage(job_id, 'generating'): return
            layout = WarehouseLayoutGenerationService().generate(analysis, layout_config) if generate else None
            with self.lock:
                job = self.jobs[job_id]
                if job['status'] == 'cancelled': return
                job['analysis'] = analysis.model_dump(mode='json', by_alias=True)
                job['layout'] = layout.layout.model_dump(mode='json', by_alias=True) if layout else None
                job['warnings'] = ([w.model_dump(mode='json', by_alias=True) for w in layout.layout.warnings] if layout else [w.model_dump(mode='json', by_alias=True) for w in analysis.warnings])
                if layout: job['metadata']['suggested_corrections'] = layout.suggested_corrections
                job['status'] = 'completed'; job['metadata']['updated_at'] = now(); job['_finished'] = monotonic()
        except (ImageProcessingError, AnalysisError, ValueError) as error:
            code = getattr(error, 'code', 'invalid_input')
            message = str(error) if isinstance(error, (ImageProcessingError, AnalysisError)) else 'The input could not be processed.'
            self._fail(job_id, code, message)
        except Exception:
            self._fail(job_id, 'internal_error', 'The job could not be completed.')
        finally:
            with self.lock:
                self.jobs[job_id]['_running'] = False
                self.active_fingerprints.discard(fingerprint)

    def _fail(self, job_id, code, message):
        with self.lock:
            job = self.jobs[job_id]
            if job['status'] == 'cancelled': return
            job['status'] = 'failed'; job['error'] = {'code': code, 'message': message}
            job['metadata']['updated_at'] = now(); job['_finished'] = monotonic()

    def close(self):
        with self.lock:
            for job_id in list(self.jobs): self.cancel(job_id)
        self.pool.shutdown(wait=False, cancel_futures=True)
