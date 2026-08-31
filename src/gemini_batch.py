"""Gemini native Batch API wrappers for the 94k relation-extraction run.

DEPRECATED / RETIRED.
The evidence graph does NOT use Gemini. The Stage-B verifier is the AWS Bedrock gateway model
`gpt-oss-120b` (BEDROCK_BASE_URL / BEDROCK_API_KEY). No default run path resolves here any
more: scripts/run_spine_batch.py's DEFAULT_MODEL and --api-key-env were repointed to Bedrock,
and src/cost_meter.py's default price table no longer carries a Gemini entry.

This module is retired in place, not deleted: tests/test_gemini_batch.py,
tests/test_gemini_batch_model_version.py and tests/test_gemini_batch_thinking_budget.py cover
it structurally, and `RecordingBackend`/`CannedBackend` are reused by the batch-shaped tests.
Do not wire it into a new run path.

Three public building blocks (pure, no network at import time):

  request_key(system, user, temperature, max_new_tokens) -> str
    Stable SHA-1 hash that uniquely identifies one model call.

  to_generate_content_request(system, user, *, temperature, max_new_tokens) -> dict
    The native Gemini GenerateContentRequest body (NOT the OpenAI-compat layer).

  parse_batch_output_line(obj_or_str) -> (key, text|None, error|None)
    Decode one line of the batch output JSONL.

Two backend adapters that implement the same .sample() interface as OllamaSpineBackend,
so the UNCHANGED classify_pair / classify_type_cite verdict logic runs through them:

  RecordingBackend
    Used at SUBMIT time. Appends {key, request} to an internal list (deduped by key)
    and returns a harmless placeholder string. The caller's verdict is discarded —
    we are just harvesting the prompts; the real verdict comes from CannedBackend.

  CannedBackend
    Used at COLLECT time. Constructed from {key: text}; .sample() computes
    request_key and returns the pre-fetched text so the UNCHANGED verdict logic
    replays the batch responses faithfully.

One thin REST wrapper (all HTTP in tiny, injectable methods):

  GeminiBatchClient
    upload_input(jsonl_path) -> file_uri
    create_batch(model, input_ref, display_name) -> job_name
    get_batch(name) -> batch_object dict
    download_output(file_name) -> str (raw JSONL text)

All HTTP is done through an injectable transport so tests never touch the real API.

Operator constraints (enforced here, never auto-run):
  * Batch API ONLY for the 94k run (never real-time calls at this scale).
  * The orchestrator (run_spine_batch.py) must print a cost/confirmation note and
    real API on import or during any test.

TODO (confirm before the real run):
  * thinkingConfig: the synchronous OpenAI-compat path uses reasoning_effort=low; the
    native-batch equivalent is presumably generationConfig.thinkingConfig (subfield e.g.
    thinkingBudget / thinkingLevel — UNCONFIRMED from docs); omitted for now → confirm
    against the live API before the real run, or accept the model default. Do not add an
    unverified field.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from src.hyperparams_config import HP

# Gemini Batch API constants

GEMINI_BATCH_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_FILES_UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/v1beta/files"

# Completed states — poll until the job is in this set.
# CONFIRMED against the live Gemini Batch API (2026-06-17 smoke test):
# metadata.state uses BATCH_STATE_* prefix, not JOB_STATE_*.
# Enum values observed: BATCH_STATE_PENDING, BATCH_STATE_RUNNING,
#   BATCH_STATE_SUCCEEDED, BATCH_STATE_FAILED, BATCH_STATE_CANCELLED, BATCH_STATE_EXPIRED.
BATCH_COMPLETED_STATES = frozenset({
    "BATCH_STATE_SUCCEEDED",
    "BATCH_STATE_FAILED",
    "BATCH_STATE_CANCELLED",
    "BATCH_STATE_EXPIRED",
})

# Placeholder returned by RecordingBackend so the verdict logic completes without
# crashing (it just enumerates the prompts; the returned verdict is discarded).
_RECORDING_PLACEHOLDER = "a"


# extract_job_state

def extract_job_state(job: dict) -> str:
    """Extract the state string from a Gemini Batch job object.

    CONFIRMED live API shape (2026-06-17 smoke test):
      - Top-level "state" is ABSENT.
      - State is at job["metadata"]["state"] with BATCH_STATE_* enum values.
      - job["done"] is True when the job has reached a terminal state.

    Priority order (most-specific first, tolerant of legacy shapes):
      1. job["metadata"]["state"]  — live API primary path
      2. job["state"]              — tolerant fallback for any legacy/alternate shape
      3. "BATCH_STATE_SUCCEEDED"   — synthesised when done:true and no state field present
      4. ""                        — unknown / still in progress

    Returns a string (never raises).
"""
    # Primary: live API path
    metadata = job.get("metadata")
    if isinstance(metadata, dict):
        state = metadata.get("state", "")
        if state:
            return state

    # Fallback 1: top-level state (legacy or alternate shapes)
    state = job.get("state", "")
    if state:
        return state

    # Fallback 2: done:true with no state field → terminal, treat as SUCCEEDED
    if job.get("done") is True:
        return "BATCH_STATE_SUCCEEDED"

    return ""


# request_key

def request_key(
    system: str,
    user: str,
    temperature: float,
    max_new_tokens: int,
    thinking_budget: int | None = None,
) -> str:
    """Stable SHA-1 hash identifying one model call.

    All parameters are included so two calls that differ only in temperature, token
    budget, or thinking budget get distinct keys. The encoding is deterministic across
    runs: fields joined with a NUL separator (unlikely to appear in prompts), then SHA-1
    hex. Collision probability under SHA-1 is negligible at the 94k+ scale.

    BACK-COMPAT: ``thinking_budget=None`` (the historical default) appends NOTHING, so the
    hash is byte-identical to the pre-thinkingConfig 4-field key — existing recorded keys
    and canned lookups keep matching.
"""
    payload = "\x00".join([system, user, str(float(temperature)), str(int(max_new_tokens))])
    if thinking_budget is not None:
        payload += "\x00tb=" + str(int(thinking_budget))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


# to_generate_content_request

def to_generate_content_request(
    system: str,
    user: str,
    *,
    temperature: float,
    max_new_tokens: int,
    thinking_budget: int | None = None,
) -> dict:
    """Build the native Gemini GenerateContentRequest dict (not the OpenAI-compat layer).

    Shape (verified from official docs):
            "contents": [{"role": "user", "parts": [{"text": "<USER PROMPT>"}]}],
            "systemInstruction": {"parts": [{"text": "<SYSTEM PROMPT>"}]},
            "generationConfig": {"temperature": T, "maxOutputTokens": N}

    LIVE FINDING (2026-06-17 smoke test against real Gemini Batch API):
      - gemini-3.5-flash batch jobs run correctly WITHOUT thinkingConfig in the request.
      - The model spends ~200–270 hidden thinking tokens/call by default (observed in
        usageMetadata.thoughtsTokenCount in the output JSONL).
      - maxOutputTokens=1024 is sufficient headroom — no truncation observed.
      - generationConfig.thinkingConfig.thinkingBudget is the cost lever. Semantics:
          thinking_budget=None -> omit thinkingConfig (model default ~200-270 thinking tokens) — BACK-COMPAT
          thinking_budget=0    -> disable thinking (production cost lever; ~5x output-cost cut)
          thinking_budget=-1   -> dynamic / uncapped (model decides how much to think)
          thinking_budget=N>0  -> target N thinking tokens
        When thinking is ON, keep maxOutputTokens generous (thinking + answer share the budget on
        some Gemini models) — pass a larger max_new_tokens for the thinking-on path.
"""
    gen_config: dict = {
        "temperature": float(temperature),
        "maxOutputTokens": int(max_new_tokens),
    }
    if thinking_budget is not None:
        gen_config["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
    return {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": user}],
            }
        ],
        "systemInstruction": {
            "parts": [{"text": system}]
        },
        "generationConfig": gen_config,
    }


# parse_batch_output_line

def parse_batch_output_line(obj_or_str) -> tuple[str, Optional[str], Optional[dict]]:
    """Parse one line from the Gemini Batch output JSONL.

    Input: either a str (raw JSON line) or an already-decoded dict.

    Returns: (key, text_or_None, error_or_None)
      * On success: (key, joined text from candidates[0].content.parts[*].text, None)
      * On error: (key, None, error_dict)

    Precision-first: any malformed or missing field returns (key, None, error_dict)
    so a bad line never silently becomes a spurious edge.
"""
    if isinstance(obj_or_str, str):
        try:
            obj = json.loads(obj_or_str)
        except json.JSONDecodeError as exc:
            return ("", None, {"message": f"json_decode_error: {exc}"})
    else:
        obj = obj_or_str

    key = str(obj.get("key", ""))

    # Error path: the batch engine itself reported an error for this request.
    if "error" in obj and obj["error"]:
        return (key, None, obj["error"])

    # (usage extraction is done separately by parse_batch_usage so the (key,text,error)
    # contract of this function stays byte-for-byte for its existing callers.)

    # Success path: extract text from candidates[0].content.parts[*].text
    try:
        response = obj["response"]
        candidates = response["candidates"]
        if not candidates:
            return (key, None, {"message": "empty_candidates"})
        parts = candidates[0]["content"]["parts"]
        text = " ".join(p["text"] for p in parts if "text" in p)
        return (key, text, None)
    except (KeyError, IndexError, TypeError) as exc:
        return (key, None, {"message": f"parse_error: {exc}"})


# parse_batch_usage

def parse_batch_usage(obj_or_str) -> Optional[dict]:
    """Extract per-call token usage from one batch output line, mapping Gemini's
    ``response.usageMetadata`` field names onto the CostMeter / OpenAI-compat key names.

    Gemini native-batch usage shape (confirmed 2026-06-17 smoke test):
        response.usageMetadata = {
            "promptTokenCount":     <input tokens>,
            "candidatesTokenCount": <visible output tokens>,
            "totalTokenCount":      <prompt + candidates + thoughts>,
            "thoughtsTokenCount":   <hidden reasoning, billed as output>,
    CostMeter.record derives reasoning as (total - prompt - completion) when a prompt
    count is present, so mapping ``totalTokenCount -> total_tokens`` makes the hidden
    thinking tokens BILL correctly as output (the ~95x undercount this module's cost
    metering exists to prevent). Only the three fields CostMeter reads are emitted.

    Returns None when no usageMetadata is present (a None lets CostMeter.record flag a
    missing-usage call rather than silently under-count) — precision-first, never guess.
"""
    if isinstance(obj_or_str, str):
        try:
            obj = json.loads(obj_or_str)
        except json.JSONDecodeError:
            return None
    else:
        obj = obj_or_str
    if not isinstance(obj, dict):
        return None
    response = obj.get("response")
    if not isinstance(response, dict):
        return None
    um = response.get("usageMetadata")
    if not isinstance(um, dict):
        return None
    usage: dict = {}
    prompt = um.get("promptTokenCount")
    cand = um.get("candidatesTokenCount")
    total = um.get("totalTokenCount")
    if prompt is not None:
        usage["prompt_tokens"] = int(prompt)
    if cand is not None:
        usage["completion_tokens"] = int(cand)
    if total is not None:
        usage["total_tokens"] = int(total)
    return usage or None


# RecordingBackend

class RecordingBackend:
    """Backend that records (deduped) request dicts instead of calling the API.

    Implements the same .sample() interface as OllamaSpineBackend so the UNCHANGED
    classify_pair / classify_type_cite / verify_entailment verdict logic can run
    through it to enumerate every prompt without touching the real API.

    At submit time the caller drains .requests (a list of {key, request} dicts) to
    build the batch input JSONL. Deduplication is by key so a recurring pair that
    resolves to the same prompt is recorded only once.

    .sample() returns _RECORDING_PLACEHOLDER ("a") so the calling verdict logic
    completes and returns an ACCEPT verdict — the verdict is DISCARDED at submit time;
    only the recorded prompts matter.
"""

    def __init__(self, thinking_budget: int | None = None) -> None:
        self.requests: list[dict] = []
        self._seen_keys: set[str] = set()
        self._thinking_budget = thinking_budget

    def sample(self, *, system: str, user: str, temperature: float, max_new_tokens: int) -> str:
        key = request_key(system, user, temperature, max_new_tokens,
                          thinking_budget=self._thinking_budget)
        if key not in self._seen_keys:
            self._seen_keys.add(key)
            self.requests.append({
                "key": key,
                "request": to_generate_content_request(
                    system, user, temperature=temperature, max_new_tokens=max_new_tokens,
                    thinking_budget=self._thinking_budget,
                ),
            })
        return _RECORDING_PLACEHOLDER


# CannedBackend

class CannedBackend:
    """Backend that replays pre-fetched batch responses.

    Constructed from {key: text} (typically built from the batch output JSONL).
    .sample() computes request_key for the call and returns the stored text, so the
    UNCHANGED classify_pair / classify_type_cite verdict logic sees the real model
    outputs and produces the same verdicts it would have in a live run.

    Raises KeyError with a clear message if a key is missing — a missing key means
    the batch output is incomplete, which must never silently produce a spurious edge.
"""

    def __init__(self, responses: dict[str, str], thinking_budget: int | None = None) -> None:
        self._responses = dict(responses)
        self._thinking_budget = thinking_budget

    def sample(self, *, system: str, user: str, temperature: float, max_new_tokens: int) -> str:
        key = request_key(system, user, temperature, max_new_tokens,
                          thinking_budget=self._thinking_budget)
        if key not in self._responses:
            raise KeyError(
                f"CannedBackend: key {key!r} not found in batch responses. "
                "This means the collect step is missing a response that the submit "
                "step recorded. The batch output JSONL may be incomplete."
            )
        return self._responses[key]


# GeminiBatchClient

def _default_http():
    """Return the default urllib-based HTTP transport.

    Tests inject a fake transport instead. Full transport interface:

        transport.post(url: str, headers: dict, body_bytes: bytes) -> dict
            Plain POST; parse JSON response body.

        transport.get(url: str, headers: dict) -> dict
            Plain GET; parse JSON response body.

        transport.get_text(url: str, headers: dict) -> str
            Plain GET; return raw response text.

        transport.start_resumable(url: str, headers: dict, body: bytes) -> dict
            POST that starts a resumable upload. Returns the response *headers* as a
            lowercase-keyed dict (not the body). Used by upload_input step 1 to read
            the x-goog-upload-url header.

        transport.post_raw(url: str, headers: dict, body_bytes: bytes) -> dict
            POST raw bytes (the upload+finalize step of a resumable upload); parse
            JSON response body. Used by upload_input step 2.
"""
    from urllib import request as urlrequest  # noqa: PLC0415 (inside function for testability)
    from urllib import error as urlerror  # noqa: PLC0415
    import json as _json  # already imported at module level but re-alias for clarity

    class _UrllibTransport:
        def _open(self, url, headers, data=None):
            req = urlrequest.Request(url, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
            try:
                with urlrequest.urlopen(req, timeout=HP.Fetch.GEMINI_BATCH_TIMEOUT_SECONDS) as resp:
                    raw = resp.read().decode("utf-8")
            except urlerror.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:800]
                raise RuntimeError(f"HTTP {e.code} on {url}: {body}") from e
            return raw

        def post(self, url, headers, body_bytes):
            return _json.loads(self._open(url, headers, data=body_bytes))

        def get(self, url, headers):
            return _json.loads(self._open(url, headers))

        def get_text(self, url, headers):
            return self._open(url, headers)

        def start_resumable(self, url, headers, body):
            """POST the start command; return response headers as a lowercase-keyed dict."""
            req = urlrequest.Request(url, data=body, headers=headers, method="POST")
            try:
                with urlrequest.urlopen(req, timeout=HP.Fetch.GEMINI_BATCH_TIMEOUT_SECONDS) as resp:
                    return {k.lower(): v for k, v in resp.headers.items()}
            except urlerror.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:800]
                raise RuntimeError(f"HTTP {e.code} on resumable-start {url}: {detail}") from e

        def post_raw(self, url, headers, body_bytes):
            """POST raw bytes (upload+finalize); parse JSON response body."""
            return _json.loads(self._open(url, headers, data=body_bytes))

    return _UrllibTransport()


class GeminiBatchClient:
    """Thin REST wrapper for the Gemini native Batch API.

    All HTTP is isolated in tiny methods so tests can pass a fake transport.
    The default transport is urllib (no third-party dependencies).

    Injectable transport interface:
        transport.post(url: str, headers: dict, body_bytes: bytes) -> dict
        transport.get(url: str, headers: dict) -> dict
        transport.get_text(url: str, headers: dict) -> str

    API key is passed as the x-goog-api-key header (native REST auth, NOT Bearer).
"""

    def __init__(self, api_key: str, transport=None) -> None:
        self.api_key = api_key
        self._transport = transport if transport is not None else _default_http()

    def _headers(self) -> dict:
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    def upload_input(self, jsonl_path: str) -> str:
        """Upload a batch input JSONL via the Gemini Files API (2-step resumable protocol).

        Step 1 — start: POST to GEMINI_FILES_UPLOAD_URL with metadata and upload-control
        headers. Reads the x-goog-upload-url from the response headers.

        Step 2 — upload+finalize: POST the raw JSONL bytes to the upload URL obtained in
        step 1. Parses the JSON response {"file": {"name": "files/...", "uri": "..."}} and
        returns file.name (e.g. "files/<id>").

        Raises RuntimeError if the finalize response does not contain file.name.
"""
        with open(jsonl_path, "rb") as fh:
            data = fh.read()
        num_bytes = len(data)
        display_name = str(jsonl_path).rsplit("/", 1)[-1]

        # Step 1: start the resumable upload session.
        start_headers = {
            "x-goog-api-key": self.api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(num_bytes),
            "X-Goog-Upload-Header-Content-Type": "application/jsonl",
            "Content-Type": "application/json",
        }
        start_body = json.dumps({"file": {"display_name": display_name}}).encode("utf-8")
        resp_headers = self._transport.start_resumable(
            GEMINI_FILES_UPLOAD_URL, start_headers, start_body
        )
        upload_url = resp_headers.get("x-goog-upload-url")
        if not upload_url:
            raise RuntimeError(
                f"upload_input: step 1 response headers missing x-goog-upload-url. "
                f"Got headers: {list(resp_headers.keys())}"
            )

        # Step 2: upload bytes and finalize.
        finalize_headers = {
            "Content-Length": str(num_bytes),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        }
        resp = self._transport.post_raw(upload_url, finalize_headers, data)
        try:
            return resp["file"]["name"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(
                f"upload_input: step 2 finalize response missing file.name. "
                f"Got: {resp}"
            ) from exc

    def create_batch(self, model: str, input_ref: str, display_name: str) -> str:
        """Create a batch job from an uploaded file reference.

        POST https://generativelanguage.googleapis.com/v1beta/models/{model}:batchGenerateContent
        Returns the job name (used to poll with get_batch).

        input_ref: a file name as returned by upload_input (e.g. "files/<id>").
"""
        url = f"{GEMINI_BATCH_BASE_URL}/models/{model}:batchGenerateContent"
        body = {
            "batch": {
                "display_name": display_name,
                "input_config": {
                    "file_name": input_ref,
                },
            }
        }
        resp = self._transport.post(url, self._headers(), json.dumps(body).encode("utf-8"))
        try:
            return resp["name"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(f"create_batch: unexpected API response: {resp}") from exc

    def get_batch(self, name: str) -> dict:
        """Poll a batch job by name. Returns the full job object dict.

        name: the job name as returned by create_batch (e.g. "batches/<job_id>").
        The job object contains: name, state, dest, error (if failed).
"""
        url = f"{GEMINI_BATCH_BASE_URL}/{name}"
        return self._transport.get(url, self._headers())

    def get_model_version(self, model: str) -> str:
        """Return the dated snapshot fingerprint for a model from ListModels metadata.

        ``gemini-3.5-flash`` has NO callable dated snapshot — only the floating alias
        resolves (verified live 2026-06-21: appending a date 404s). The ListModels
        ``version`` field (e.g. ``"3.5-flash-05-2026"``) is the sole snapshot fingerprint.
        Recording it at submit time turns *silent* cross-day model drift (measured F1
        0.91->0.85 on identical input) into a *recorded*, auditable version, restoring
        reproducibility-of-record for the produced graph. See PRESCALE_AUDIT_V2 (retired) C1.

        Best-effort: returns "" if the field/response is malformed (never raises here so the
        caller decides how to treat an unresolved fingerprint).
"""
        url = f"{GEMINI_BATCH_BASE_URL}/models/{model}"
        resp = self._transport.get(url, self._headers())
        return resp.get("version", "") if isinstance(resp, dict) else ""

    def download_output(self, file_name: str) -> str:
        """Download the output file by its file name. Returns raw JSONL text.

        file_name: value of metadata.output.responsesFile from the completed job object
        (e.g. "files/batch-<output_id>").

        CONFIRMED two-step download sequence (live Gemini Batch API, 2026-06-17):
          Step 1 — GET {BASE}/{file_name}  → file metadata JSON containing downloadUri.
                   Shape: {"name": "...", "downloadUri": "https://.../:download?alt=media",
                           "state": "ACTIVE", "mimeType": "application/jsonl", ...}
          Step 2 — GET downloadUri         → actual JSONL content (raw text).

        We fetch metadata first and follow downloadUri rather than constructing
        {BASE}/{file_name}:download?alt=media directly, because the metadata response
        contains the authoritative downloadUri (includes the API key in alt=media form)
        and is robust to any future URL-shape changes in the Files API.
"""
        # Step 1: fetch file metadata to obtain the authoritative downloadUri.
        meta_url = f"{GEMINI_BATCH_BASE_URL}/{file_name}"
        metadata = self._transport.get(meta_url, self._headers())
        download_uri = metadata.get("downloadUri")
        if not download_uri:
            raise RuntimeError(
                f"download_output: file metadata for {file_name!r} missing downloadUri. "
                f"Got metadata keys: {list(metadata.keys())}"
            )
        # Step 2: fetch actual JSONL content from the downloadUri.
        return self._transport.get_text(download_uri, self._headers())
