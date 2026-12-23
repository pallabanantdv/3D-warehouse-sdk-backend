# Warehouse AI Backend

Foundation for the warehouse digital twin service. Health endpoints report process availability only. There is no database.

## Windows PowerShell setup

From this directory, with Python 3.11 or newer installed:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m uvicorn app.main:app --reload --port 8000
```

Use another compatible Python version if 3.13 is unavailable. If PowerShell activation is restricted, invoke `.\.venv\Scripts\python.exe` directly in place of `python`. Set `CORS_ORIGINS` in `.env` to a JSON array of exact frontend origins; defaults cover local Vite ports 5173 and 5174. Set `LOG_LEVEL` to a standard Python logging level. Do not commit `.env` or credentials.

Check `http://127.0.0.1:8000/health` and `/api/v1/health`; Swagger UI is at `/docs` and OpenAPI JSON at `/openapi.json`. Run tests with `python -m pytest`.

## Gemini provider

Set `GEMINI_API_KEY` in your private `.env`, never in `.env.example`. `GEMINI_MODEL` defaults to `gemini-3.8-flash`, a multimodal Flash model listed by [Google's model documentation](https://aistudio.google.com/docs/models/gemini-3.8-flash); check [pricing and free-tier eligibility](https://aistudio.google.com/docs/pricing#gemini-3.8-flash) for your project before use. No model fallback or billing change occurs automatically. `AI_TIMEOUT_SECONDS` sets the per-attempt network timeout, `AI_MAX_RETRIES` the number of additional transient retries, and `AI_MAX_OUTPUT_TOKENS` the output cap. 429 is reported as quota or rate limit without retry because the response may represent exhausted quota. 401/403 are reported as authentication or permission failures. The provider validates JSON with the caller's Pydantic schema. Supported images are JPEG, PNG, WebP, HEIC and HEIF. Inputs must be validated and size-limited by the caller.

`GeminiVisionProvider.is_available()` checks configuration only, not connectivity. Gemini's response schema omits array count bounds to reduce grammar complexity; the original Pydantic models still enforce those limits after generation. `MockVisionProvider` accepts a caller-supplied response dictionary and makes no network requests. To explicitly verify live connectivity, run `python -m scripts.verify_gemini` from this directory after configuring a key. This makes one real model request and may consume quota or incur charges. The script exits nonzero if unconfigured or unsuccessful.

The service boundary is independent of FastAPI and Gemini. Storage, authorization and layout generation remain future work.

`APP_ENV`, `APP_PORT`, and `AI_PROVIDER` are reserved examples; this phase does not wire them into application behavior. Construct either provider explicitly in application code.

## Image preprocessing

`POST /api/v1/images/preprocess` accepts multipart `images` (one or more warehouse photographs) and optional `floor_plans` (zero or more images). Each field may be repeated. JPEG, PNG and WebP are identified from their actual bytes, not filenames or supplied MIME types. Animated images, corrupt files and decompression bombs are rejected. The service never calls Gemini. The response contains unique IDs, roles, original format and dimensions, processed dimensions, original byte size, and base64-encoded JPEG data and thumbnail. Original dimensions are before EXIF orientation correction; processed dimensions are after correction and resizing. Generated images are returned only in the response and are not saved server-side.

Defaults can be changed in `.env`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `MAX_IMAGE_SIZE_MB` | 10 | Maximum encoded bytes per image (MiB). |
| `MAX_IMAGES_PER_REQUEST` | 5 | Total warehouse and floor-plan image count. |
| `MAX_REQUEST_SIZE_MB` | 55 | Maximum multipart body, including boundaries and fields (MiB). |
| `MAX_IMAGE_DIMENSION` | 12000 | Maximum width or height before decoding. |
| `MAX_TOTAL_PIXELS` | 80000000 | Sum of original image pixels in a batch. Pillow's own bomb protection also applies. |
| `PROCESSED_MAX_DIMENSION` | 4096 | Longest output side; smaller images are not enlarged. |
| `THUMBNAIL_MAX_DIMENSION` | 512 | Longest thumbnail side. |
| `IMAGE_JPEG_QUALITY` | 92 | Output and thumbnail JPEG quality, 1–100. |

The processor applies EXIF orientation, converts to RGB, composites transparency on white, preserves aspect ratio and removes source EXIF and metadata. Full-color JPEG encoding avoids chroma subsampling; resizing and lossy compression can still obscure small labels, so review image quality and raise the output limit where needed. Pixel and dimension limits apply before resizing. An application may explicitly supply an `original_sink` callback to the framework-independent processor; by default no originals are retained. The caller owns any enabled storage, access controls and cleanup; the callback runs after batch validation and is not transactional.

The HTTP adapter bounds the full request before multipart parsing. Processing uses memory, and the multipart parser may spool uploads to temporary files which are closed after the request. Choose limits appropriate for worker memory and concurrent requests. This temporary backend currently has no authentication on the upload route; restrict network access until a host authorization adapter is added. No image retention or AI transmission is performed by this route.

## Warehouse visual analysis

`WarehouseAnalysisService` accepts preprocessed `ProcessedImage` objects and a `VisionProvider`; it is independent of FastAPI and can use `GeminiVisionProvider` or `MockVisionProvider`. It attaches image IDs and an optional `ScaleReference` to the versioned prompt in `app/prompts/warehouse_analysis_v1.txt`, requests schema-constrained JSON, then independently validates Pydantic fields, image references, unique IDs, parent types, cycles, boxes and detection limits. It returns `WarehouseVisualAnalysis` with image-space detections, observed/inferred/unknown attributes, nullable bounding boxes, existing analysis warnings and metadata, and manual corrections. Coordinates in bounding boxes range from 0 to 1 with the origin at the upper left. The separate observation result is not a `WarehouseAnalysisResult` physical layout and does not create SDK entities, operational bin records or inventory data.

Non-warehouse, uncertain and refused results are explicit scene states; a provider refusal or quota failure can also raise `AnalysisError` with a stable code. Invalid JSON, empty output, bad references and schema failures receive at most one fresh reanalysis by default (`max_repairs`, capped at two). Repair does not execute, echo or follow model output. Quota and other provider failures are not repaired. Gemini's own transient retries are separate. Model notes, visible labels and attribute values are untrusted text; any future UI must escape them. The service does not output a calibrated probability or assume model-provided confidence is reliable. Partial visibility and ambiguous arrangements are reported. A known reference is a scale hint, not a survey: perspective, occlusion and uncertain object identification limit estimates. No single photograph establishes a complete warehouse, exact dimensions or unseen objects; manual verification remains necessary.

## Digital twin REST API

The development API is local-only: it checks the actual loopback client, loopback Host, and any browser Origin against `CORS_ORIGINS`, and rejects forwarded headers. Start Uvicorn bound to loopback with proxy header processing disabled: `python -m uvicorn app.main:app --reload --port 8000 --no-proxy-headers`. Do not put it behind a proxy or expose it publicly. `app.adapters.local_access.AccessPolicy` is the boundary for a future authenticated Frappe adapter; before remote deployment implement real authentication, authorization, per-user job ownership and shared job storage. The separate legacy image preprocessing endpoint also requires network restriction.

`GET /api/v1/digital-twin/capabilities` reports configured limits and whether the Gemini key and model are configured (not connectivity). `POST /analyze` and `POST /generate` accept multipart repeated `images`, optional repeated `floor_plans`, and optional JSON string fields `analysis_config` and `layout_config` (generate only). They return HTTP 202 and a job ID. `GET /jobs/{id}` polls; `DELETE /jobs/{id}` requests cancellation and returns its current state. `POST /validate` accepts JSON `{"layout": <WarehouseAnalysisResult>, "max_entities": 10000}` and validates the contract and hierarchy, not physical geometry. Routes share an envelope with `id`, `status`, `analysis`, `layout`, `warnings`, `error` and `metadata`; request errors use HTTP 4xx/5xx, and asynchronous failures appear in the polled job's `error`. See `/docs` for fields and examples.

`analysis_config` may specify `max_repairs`, `max_detections`, optional `image_labels` (`front`, `side`, `rear` or `floor_plan`, one per uploaded image in warehouse-then-floor-plan order), and, together, `scale_image_index` (zero-based, warehouse images followed by floor plans), `scale_description` and `scale_length_meters`. Floor-plan labels must match the floor-plan upload fields. `layout_config` follows `LayoutGenerationConfig`, e.g. `{"references":{"warehouse_width":20,"rack_width":2.4}}`. Invalid input/configuration returns 422, oversized inputs 413, missing/expired jobs 404, and full job capacity 503 with `Retry-After`. Invalid image contents are reported as failed jobs after preprocessing. Provider errors, including quota exhaustion, are reported without exposing provider details or secrets.

The job stages are queued, preprocessing, analyzing, validating, generating (generation only), completed, failed and cancelled. `JOB_MAX_CONCURRENT` bounds workers, `JOB_MAX_JOBS` bounds retained/running/queued jobs, and `JOB_TTL_SECONDS` controls expiry after completion or cancellation. Image bytes are held only for job execution and multipart temporary files are closed by the request lifecycle. Cancelled queued jobs remain counted until their worker drains them. Cancellation stops subsequent stages and discards late results; an in-flight Gemini call may continue and incur charges. This in-memory manager is not durable across restarts and is unsuitable for multiple workers or production without shared storage, a durable queue and authentication.

Example PowerShell, with a configured private Gemini key (a real request can consume quota):

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/digital-twin/generate -F "images=@C:\path\warehouse.jpg" -F 'layout_config={"references":{"rack_width":2.4}}'
# Copy the returned id:
Invoke-RestMethod http://127.0.0.1:8000/api/v1/digital-twin/jobs/<job-id>
```

The integration tests inject a mock provider and verify the local flow without using Gemini quota.

Phase 08 verification: 51 backend tests passed and the opt-in Gemini test was skipped. The API flow was exercised with the mock provider, and a loopback Uvicorn server returned HTTP 200 for capabilities. Its provider configuration check reported false; no live Gemini request was made.

The opt-in real-image integration test incurs a Gemini request and sends the image to Google. In PowerShell, after setting a private API key and checking project billing/quota:

```powershell
$env:RUN_GEMINI_INTEGRATION = '1'
$env:GEMINI_INTEGRATION_IMAGE = 'C:\path\to\warehouse.jpg'
python -m pytest tests/test_gemini_image_integration.py -q
```

The test is skipped unless explicitly enabled. Normal test runs use mock provider responses and consume no Gemini quota.

## Procedural layout generation

`WarehouseLayoutGenerationService.generate(analysis, config)` converts a validated `WarehouseVisualAnalysis` to `LayoutGenerationResult`. Its `layout` is the version 1.0 `WarehouseAnalysisResult` contract; serialize with `result.layout.model_dump(mode='json', by_alias=True)` and pass it to the SDK's `adaptDigitalTwinToDesigner`, then use `WarehouseDesigner` or `Warehouse3D` and the SDK layout engine. `suggested_corrections` accompanies the layout. The backend does not render meshes or call Gemini.

The `image_derived` strategy uses detected row relationships and image-space horizontal ordering; `automatic` uses stable ID ordering. Both use schematic row spacing and configurable rack defaults. Rows are not a reconstruction of depth. Explicit `rack_placements` can provide floor-center X/Z and yaw in radians by detection ID. Visible shelf order is estimated bottom to top from image positions; containers are placed schematically within their parent shelf. Direct rack containers receive an inferred shelf. Source-supported zones are kept, while racks without one go into an explicitly named unassigned zone. Non-hierarchical detections remain in the detection list; unparented or unsupported containers and shelves produce manual-placement warnings. Each generated entity gets a stable hash-based draft ID, source image provenance and inferred status. IDs are deterministic for identical image/detection IDs and inputs, not operational IDs.

`LayoutReferences` accepts warehouse width, depth and height, rack width and height, and aisle width in meters. `reference_detection_id` plus `reference_width` supplies a known width for a specific boxed detection; the service estimates widths of boxed racks in the same image using image-plane ratios. Perspective and varying depth make those estimates unreliable, so warnings require review. A Phase 06 free-text scale reference alone cannot identify a geometric reference; explicitly supply the detection ID and width. No uncalibrated pixel coordinate is treated as a physical meter. Root dimensions remain null where unknown; the SDK computes a visual floor around rack bounds. Defaults are visual approximations and should not be used as verified measurements or safety clearances.

Generation reports rack footprint overlap, supplied warehouse boundary conflicts and generated shelf/bin clearance or overlap issues without removing objects. All racks rest on the schematic Y=0 floor. The service does not perform a full building, aisle-safety or capacity assessment. Review placement, dimensions, any unlinked detections and all warnings before use.

Phase 03 verification: `python -m pytest -q` passed 11 tests using mocks. The live verification script was not run; no real Gemini connectivity or account quota was verified.

## Verification

On Windows with Python 3.13, the setup above installed the requirements successfully. `python -m pytest -q` passed all 3 tests; Starlette emitted a TestClient/httpx deprecation warning. Starting Uvicorn with the documented reload command succeeded, and both health endpoints returned HTTP 200 with `{"status":"ok"}`. The test server was stopped after verification.

### Multiple views and floor plans

The wizard accepts front, side, rear, aisle and floor-plan images, with optional viewing directions. A floor plan may be submitted alone or with photographs. Files are bounded by the configured image and request limits. Image descriptions and visible text are untrusted. The model compares views semantically; it is not photogrammetry or a precise 3D survey.

Each detection retains its source image. Cross-image rack identities are ambiguous: the service retains every detection and flags possible duplication for manual review. Strongly overlapping same-image rack boxes are also flagged. Matching observed labels with conflicting attributes trigger conflict warnings; labels alone do not establish identity. Review detections, remove duplicates and correct measurements in the draft. Automatic cross-image merging, transferring shelf observations between views and matching photo appearance to floor-plan footprints are not yet implemented.

A known feature and length can be supplied as a floor-plan scale hint to the model; it does not automatically establish a pixel scale. If both known warehouse width and depth and exactly one plan boundary are supplied, rack footprint centers inside that boundary receive approximate floor-relative positions. Other placements use schematic defaults. Skew, cropping, plan symbols and boundary interpretation can invalidate the estimate; check all dimensions and positions manually. No unscaled pixels are interpreted as meters.

### Security and production deployment (reviewed 2026-12-16)

Run local development on loopback (`python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`). The default loopback/origin policy protects both digital-twin and image-preprocessing endpoints; it is not user authentication. Before any public or reverse-proxy deployment, replace the access policy with authenticated, authorized, tenant-aware access, TLS, origin and CSRF controls appropriate to the host, and enforce upload, rate and cost limits at a trusted gateway. Never trust client-supplied forwarding headers. Keep API keys in a server-side secret manager; do not commit `.env` or put credentials in the browser.

`JOB_RATE_LIMIT` and `JOB_RATE_WINDOW_SECONDS` bound accepted analysis submissions per process. Identical in-flight inputs and configuration receive HTTP 409; rate-limited requests receive HTTP 429. These safeguards, job concurrency, expiry and storage are process-local and reset at restart; they are not a substitute for a shared, per-user or per-tenant limiter, durable queue and shared job store in production. Image bytes are held in bounded memory while queued/processing; they are not written as original files or cached. Completed analysis and layout results remain in memory until job expiry. There is no persistent image storage or analysis cache. Cancelling a submitted provider request may not stop processing or billing.

Validate content, image count, body size, dimensions and decoded pixels at the gateway as well as the application. The pipeline never treats image text as instructions and does not execute model output, but prompt instructions cannot guarantee immunity to prompt injection: validate all results and require human review. React renders output as text. Keep model and provider errors generic and do not log image bytes, keys, prompts or provider response bodies. Do not infer the amount of remaining provider quota. Gemini retries are bounded and never switch models automatically.

Google's [Gemini API Additional Terms](https://ai.google.dev/gemini-api/terms) (effective March 23, 2026, checked 2026-12-16) say not to submit confidential, sensitive or personal information to Unpaid Services; content and responses may be used to improve products and reviewed by people. Paid Services have different data-use terms and limited logging; billing activation does not imply zero retention. Review the applicable terms, project billing status, region, organization policy and Google's [retention documentation](https://ai.google.dev/gemini-api/docs/zdr) before processing warehouse photos. No billing or paid-model fallback is enabled by this application.

The SDK reuses the renderer and peer dependencies and cleans up upload object URLs and polling on unmount. The feature is exported from the main SDK bundle: a separate lazy-loadable entry and incremental layout recalculation are not yet implemented. Large edits can recalculate the layout; profile representative scenes and set restrictive entity limits before production. Cancellation after a network interruption is best effort.
