from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib import error as urlerror
from urllib import request as urlrequest

from src.cost_meter import CostMeter
from src.hyperparams_config import HP


POSITIVE = "positive"
NEGATIVE = "negative"
UNRELATED = "unrelated"
# DEPRECATED / RETIRED: The evidence graph does NOT use Gemini; the verifier is the AWS Bedrock
# gateway model `gpt-oss-120b` (BEDROCK_BASE_URL / BEDROCK_API_KEY). This constant and the
# is_gemini_* helpers below are LOAD-BEARING and kept: they back the base-url/model-id consistency
# assertion (a `gemini-*` id pointed at a non-Gemini URL must still raise) and the `gemini` family
# entry in _MODEL_FAMILIES, which the proposer!=verifier independence resolver depends on. Nothing
# here is a default any more — no run path resolves to this URL.
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


MODEL_FAMILY_MAP: dict[str, str] = {
    "biomistral_7b": "BioMistral/BioMistral-7B",
    "mistral_7b_instruct": "mistralai/Mistral-7B-Instruct-v0.1",
    "mixtral_8x7b_instruct": "mistralai/Mixtral-8x7B-Instruct-v0.1",
    "zephyr_7b_beta": "HuggingFaceH4/zephyr-7b-beta",
}


# MODEL-FAMILY RESOLVER — the proposer/verifier anti-collusion primitive
#
# Why it exists. Stage-B's whole faithfulness claim is "this edge was verified by a model that did
# NOT propose it". That claim is worth nothing unless proposer and verifier have UNCORRELATED failure
# modes — and two checkpoints of the SAME model family share weights, tokenizer and training data, so
# 2026-07-10 review (§7.6).
#
# The bug this blocks. A naive string compare passes the independence check trivially —
#     "anthropic.claude-haiku-4-5"  !=  "us.anthropic.claude-opus-4-8"     -> "independent"  (WRONG)
# — and the leading-alphabetic-token regex that preceded this resolver was worse still: it was wrong
# in BOTH directions on Bedrock ids, because a cross-region inference-profile prefix is a ROUTING
# region, not a vendor:
#     "anthropic.claude-haiku-4-5"    -> "anthropic"   (should be claude)
#     "us.anthropic.claude-opus-4-8"  -> "us"          (should be claude)  <- two Claudes look DIFFERENT
#     "us.amazon.nova-pro-v1:0"       -> "us"          (should be nova)    <- Claude and Nova look SAME
# So the resolver must strip the routing prefix AND the vendor prefix and match the MODEL LINE.
#
# RULE SHAPE (named per the project documentation, rule 8). POSITIVE SYSTEM: ``_MODEL_FAMILIES`` enumerates only the
# families we can PROVE. Anything else resolves to "" (unknown), and ``assert_distinct_model_family``
# treats unknown as a HARD FAILURE. We refuse to spend on a pair whose independence we cannot prove;
# a default-allow (negative) resolver would silently green-light every model we forgot to register.
#
# Weight lineage, not brand. A fine-tune inherits its base model's weights, so it inherits its failure
# modes: BioMistral (continued pre-train of Mistral-7B) and Zephyr-7B (fine-tune of Mistral-7B-v0.1)
# both resolve to "mistral"; MedGemma (fine-tune of Gemma) resolves to "gemma". Erring toward COLLISION
# while a false "different family" lets collusion through silently and is UNRECOVERABLE after the spend.
#
# NOT ``MODEL_FAMILY_MAP`` ABOVE. That maps a short ALIAS -> a full HF model id (the local-teacher
# lookup). This resolver runs the other way: a full model id -> its family, for the gate.

# Bedrock cross-region inference-profile prefixes. A leading ``us.``/``eu.``/``global.`` names a
# ROUTING region, never a vendor — it must be stripped before the vendor segment is read.
_ROUTING_PREFIXES: frozenset[str] = frozenset({
    "us", "eu", "apac", "global", "us-gov", "jp", "au", "ca",
})

# Dot-separated provider segments on Bedrock ids ("anthropic.claude-*", "amazon.nova-*", ...).
# (HuggingFace org prefixes like "mistralai/" are consumed by the "/" split instead.)
_VENDOR_PREFIXES: frozenset[str] = frozenset({
    "anthropic", "amazon", "meta", "mistral", "cohere", "ai21", "deepseek", "qwen",
    "writer", "stability", "luma", "twelvelabs", "openai", "google", "microsoft",
    "nvidia", "moonshot",
})

# Model-line tokens -> family. Ordered: most specific first. Substring match, so a fine-tune whose
# name embeds its base ("biomistral", "medgemma") lands on the BASE family.
_MODEL_FAMILIES: tuple[tuple[str, str], ...] = (
    ("claude",     "claude"),
    ("nova",       "nova"),
    ("titan",      "titan"),
    ("llama",      "llama"),
    ("biomistral", "mistral"),   # BioMistral = continued pre-train of Mistral-7B  -> same weights
    ("mixtral",    "mistral"),   # Mixtral    = Mistral's MoE                      -> same lab/recipe
    ("zephyr",     "mistral"),   # Zephyr-7B  = fine-tune of Mistral-7B-v0.1       -> same weights
    ("mistral",    "mistral"),
    ("gemini",     "gemini"),   # RETIRED as a run target 2026-07-19; entry KEPT so the
                                # proposer!=verifier resolver still classifies historical ids.
    ("medgemma",   "gemma"),     # MedGemma   = fine-tune of Gemma                 -> same weights
    ("gemma",      "gemma"),
    ("deepseek",   "deepseek"),
    ("qwen",       "qwen"),
    ("command",    "command"),   # Cohere Command
    ("jamba",      "jamba"),     # AI21
    ("palmyra",    "palmyra"),   # Writer
    ("phi",        "phi"),
    ("grok",       "grok"),
    ("gpt",        "gpt"),
)

# Vendors whose vendor token ALONE determines the family — used only when the model line itself is
# unregistered. ``anthropic -> claude`` is the load-bearing row: ANY ``anthropic.*`` id is a Claude,
# including a model line released after this table was written. Without it, an unregistered Claude id
# would resolve to "" and could be paired with a registered one under a *different* label.
# ``amazon`` is deliberately ABSENT: it ships several distinct lines (nova, titan), so a vendor-level
# fallback there would collapse genuinely independent models into one family.
_VENDOR_FAMILY: dict[str, str] = {
    "anthropic": "claude",
    "deepseek": "deepseek",
    "qwen": "qwen",
    "cohere": "command",
    "ai21": "jamba",
    "moonshot": "moonshot",
    "writer": "palmyra",
    "openai": "gpt",
}


def resolve_model_family(model_id: str | None) -> str:
    """Normalize any model id to its FAMILY; "" when the family cannot be proven.

    Handles, in order: Bedrock ARNs and HuggingFace org prefixes (``.../<id>``), Ollama tags and
    Bedrock version suffixes (``<id>:4b`` / ``<id>-v1:0``), cross-region inference-profile prefixes
    (``us.`` / ``eu.`` / ``apac.`` / ``global.``), and the vendor segment (``anthropic.`` / ``amazon.``).

    All of these resolve to the SAME family ``"claude"`` — which is the entire point, since a naive
    string compare would call every pair of them "independent":

    >>> [resolve_model_family(m) for m in (
    ...     "anthropic.claude",
    ...     "anthropic.claude-haiku-4-5-20251001-v1:0",
    ...     "us.anthropic.claude-opus-4-8",
    ...     "global.anthropic.claude-sonnet-5",
    ...     "claude-opus-4-8",
    ['claude', 'claude', 'claude', 'claude', 'claude']

    while genuinely different families stay different:

    >>> [resolve_model_family(m) for m in (
    ...     "us.amazon.nova-pro-v1:0", "deepseek.r1-v1:0", "qwen.qwen3-32b-v1:0",
    ...     "meta.llama3-70b-instruct-v1:0")]
    ['nova', 'deepseek', 'qwen', 'llama']
"""
    raw = str(model_id or "").strip().lower()
    if not raw:
        return ""
    raw = raw.split("/")[-1]      # Bedrock ARN tail + HuggingFace org prefix
    raw = raw.split(":", 1)[0]    # Ollama tag ("medgemma1.5:4b") + Bedrock version ("-v1:0")
    if not raw:
        return ""

    segments = raw.split(".")
    while len(segments) > 1 and segments[0] in _ROUTING_PREFIXES:
        segments = segments[1:]          # us. / eu. / apac. / global. = ROUTING, not vendor

    vendor = segments[0] if segments[0] in _VENDOR_PREFIXES else None
    if vendor is not None and len(segments) > 1:
        segments = segments[1:]
    name = ".".join(segments)

    for token, family in _MODEL_FAMILIES:
        if token in name:
            return family
    if vendor is not None:               # unregistered model line under a single-line vendor
        return _VENDOR_FAMILY.get(vendor, "")
    return ""                            # POSITIVE SYSTEM: unproven -> unknown -> the gate denies


class ProposerVerifierCollusionError(RuntimeError):
    """Stage-B is configured so the VERIFIER shares a model family with the PROPOSER — or so that a
    family cannot be resolved at all, meaning independence cannot be PROVEN. Either way the run must
    not spend: an edge "verified" by its own author is not verified."""


SPEND_GATE_MESSAGE = (
    "STAGE-B SPEND GATE — no Stage-B without a proven Validation Rationale "
    "(the project documentation:, Negative-Space Audit Protocol, Principle 3)."
)


def assert_distinct_model_family(*, proposer: str | None, verifier: str | None,
                                 context: str = "Stage-B") -> tuple[str, str]:
    """HARD FAILURE unless proposer and verifier resolve to two DIFFERENT, KNOWN model families.

    Returns ``(proposer_family, verifier_family)`` on success. This never warns and never
    logs-and-continues — a warning would let the run spend money producing edges whose
    "independent verification" is a fiction.
"""
    p_id = str(proposer or "").strip()
    v_id = str(verifier or "").strip()
    if not p_id:
        raise ProposerVerifierCollusionError(
            f"{SPEND_GATE_MESSAGE} {context}: no PROPOSER model configured.")
    if not v_id:
        raise ProposerVerifierCollusionError(
            f"{SPEND_GATE_MESSAGE} {context}: no independent VERIFIER model configured — the "
            f"proposer ({p_id!r}) would verify its own proposals, which is not verification. "
            f"Configure a verifier from a DIFFERENT model family (e.g. proposer "
            f"'anthropic.claude-haiku-4-5' + verifier 'amazon.nova-pro-v1:0').")

    p_fam = resolve_model_family(p_id)
    v_fam = resolve_model_family(v_id)
    unknown = [m for m, f in ((p_id, p_fam), (v_id, v_fam)) if not f]
    if unknown:
        raise ProposerVerifierCollusionError(
            f"{SPEND_GATE_MESSAGE} {context}: cannot resolve a model family for {unknown!r}, so "
            f"proposer/verifier independence cannot be PROVEN. Register the model line in "
            f"src.model_backends._MODEL_FAMILIES (positive system: unproven = denied).")
    if p_fam == v_fam:
        raise ProposerVerifierCollusionError(
            f"{SPEND_GATE_MESSAGE} {context}: proposer {p_id!r} and verifier {v_id!r} are BOTH from "
            f"model family {p_fam!r} — same weights, same training data, same hallucinations. This is "
            f"the correlated-error failure named in the 2026-07-10 PI review (§7.6). NOTE the two ids "
            f"are different STRINGS, so a naive string compare would have passed this pair: the check "
            f"is on the resolved FAMILY. Choose a verifier from a different family.")
    return p_fam, v_fam


MINERVA_TEMPLATE_GENERAL_INSTRUCTION = (
    "You are an expert microbiologist who given an excerpt from a research paper can easily "
    "identify the type of relation between a microbe and a disease. Doesn't create new information, "
    "but is completely faithful to the information provided, and always gives concise answers."
)
MINERVA_TEMPLATE_INSTRUCTION = (
    "Given the following meaning of the labels, answer the following question with the appropiate label.\n"
    "positive: This type is used to annotate microbe-disease entity pairs with positive correlation, "
    "such as microbe will cause or aggravate the disease, the microbe will increase when disease occurs.\n"
    "negative: This type is used to annotate microbe-disease entity pairs that have a negative correlation, "
    "such as microbe can be a treatment for a disease, or microbe will decrease when disease occurs.\n"
    "na: This type is used when the relation between a microbe and a disease is not clear from the context or there is no relation. "
    "In other words, use this label if the relation is not positive and not negative."
)
MINERVA_TEMPLATE_EVIDENCE = (
    "Based on the above description, evidence is as follows:\n"
    "{evidence}\n\n"
    "\"What is the relationship between {microbe} and {disease}?\n"
    "\""
)


def _build_minerva_system_user(*, sentence: str, microbe: str, disease: str) -> tuple[str, str]:
    system = MINERVA_TEMPLATE_GENERAL_INSTRUCTION + "\n" + MINERVA_TEMPLATE_INSTRUCTION
    user = MINERVA_TEMPLATE_EVIDENCE.format(
        evidence=sentence,
        microbe=microbe,
        disease=disease,
    )
    return system, user


def build_minerva_prompt_messages(*, sentence: str, microbe: str, disease: str) -> tuple[str, str]:
    return _build_minerva_system_user(sentence=sentence, microbe=microbe, disease=disease)


def _format_chat_prompt(*, system: str, user: str, model_family: str) -> str:
    fam = model_family.lower()

    # MINERVA's own pipeline merged system+user for Mistral-like models.
    if "mistral" in fam or "mixtral" in fam or "biomistral" in fam:
        merged = system + "\n" + user
        return f"<s>[INST] {merged} [/INST]"
    if "zephyr" in fam:
        return f"<|system|>\n{system}</s>\n<|user|>\n{user}</s>\n<|assistant|>\n"
    if "llama" in fam:
        return (
            "<|begin_of_text|>"
            "<|start_header_id|>system<|end_header_id|>\n"
            f"{system}<|eot_id|>"
            "<|start_header_id|>user<|end_header_id|>\n"
            f"{user}<|eot_id|>"
            "<|start_header_id|>assistant<|end_header_id|>\n"
        )

    return f"System: {system}\nUser: {user}\nAssistant:"


def format_prompt_for_model(*, system: str, user: str, model_family: str) -> str:
    return _format_chat_prompt(system=system, user=user, model_family=model_family)


def is_gemini_model_id(model_id: str | None) -> bool:
    if not model_id:
        return False
    base_model_id = model_id.split(":", 1)[0].strip().lower()
    return base_model_id.startswith("gemini-")


def is_gemini_openai_base_url(base_url: str | None) -> bool:
    if not base_url:
        return False
    return "generativelanguage.googleapis.com" in base_url.lower()


def build_openai_completion_url(base_url: str) -> str:
    cleaned = base_url.rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return cleaned + "/chat/completions"


def extract_openai_message_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("missing_choices")

    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise RuntimeError("invalid_choice_shape")

    message = first_choice.get("message", {})
    if not isinstance(message, dict):
        raise RuntimeError("invalid_message_shape")

    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        text_parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "text":
                continue
            text = item.get("text")
            if isinstance(text, str):
                text_parts.append(text)
        if text_parts:
            return "\n".join(text_parts)
    # Some providers route a reasoning model's output to a reasoning field and leave
    # content empty — fall back to it so the parser can read the final label.
    for key in ("reasoning", "reasoning_content"):
        reasoning = message.get(key)
        if isinstance(reasoning, str) and reasoning.strip():
            return reasoning
    if isinstance(content, str):
        return content  # genuinely empty answer — the caller's parser fails closed
    raise RuntimeError("missing_message_content")


def extract_bedrock_message_text(payload: dict[str, Any]) -> str:
    """Text from an Anthropic-on-Bedrock ``invoke_model`` response — ``{"content": [{"type": "text",
    "text": ...}], ...}``. Joins the text blocks; raises when the shape carries no text (so the caller's
    label parser fails closed rather than silently reading a wrong field)."""
    content = payload.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts = [item.get("text") for item in content
                 if isinstance(item, dict) and item.get("type") == "text"]
        parts = [p for p in parts if isinstance(p, str) and p]
        if parts:
            return "\n".join(parts)
    raise RuntimeError("missing_bedrock_message_content")


def normalize_relation_label(text: str) -> str:
    normalized = text.strip().lower()
    first_line = normalized.splitlines()[0].strip() if normalized else ""
    first_token = first_line.split()[0].strip("()[]{}:;,.\"'") if first_line else ""

    alternatives = {
        "a": POSITIVE,
        "b": NEGATIVE,
        "c": UNRELATED,
        "d": UNRELATED,
    }
    if first_token in alternatives:
        return alternatives[first_token]

    if "positive" in normalized:
        return POSITIVE
    if "negative" in normalized:
        return NEGATIVE
    if first_token in {"na", "none", "unrelated", "relate", "related", "nan", "c", "d"}:
        return UNRELATED
    if normalized in {"na", "none", "unrelated", "relate", "related", "nan"}:
        return UNRELATED
    return UNRELATED


class BaseRelationBackend:
    backend_name = "base"

    def predict_relation(
        self,
        *,
        sentence: str,
        microbe: str,
        disease: str,
        temperature: float = 0.7,
        max_new_tokens: int = 16,
    ) -> str:
        raise NotImplementedError


@dataclass
class OpenAICompatibleRelationBackend(BaseRelationBackend):
    model_id: str
    api_base_url: str
    api_key: str | None = None
    backend_name: str = "openai_compatible"
    max_retries: int = HP.Fetch.RELATION_MAX_RETRIES
    retry_backoff_seconds: float = HP.Fetch.RELATION_RETRY_BACKOFF_SECONDS
    # Optional side-channel: when set, the response's ``usage`` block is recorded for
    # token/cost metering. NEVER changes predict_relation()'s return type (always str).
    meter: Optional[CostMeter] = None

    def __post_init__(self) -> None:
        if is_gemini_model_id(self.model_id) and not is_gemini_openai_base_url(self.api_base_url):
            raise RuntimeError(
                "gemini models require api_base_url "
                f"{GEMINI_OPENAI_BASE_URL}"
            )

    def predict_relation(
        self,
        *,
        sentence: str,
        microbe: str,
        disease: str,
        temperature: float = HP.Relation.BACKEND_TEMPERATURE,
        max_new_tokens: int = HP.Relation.BACKEND_MAX_NEW_TOKENS,
    ) -> str:
        system, user = _build_minerva_system_user(
            sentence=sentence,
            microbe=microbe,
            disease=disease,
        )
        body = {
            "model": self.model_id,
            "temperature": temperature,
            "max_tokens": max_new_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        request = urlrequest.Request(
            build_openai_completion_url(self.api_base_url),
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        attempts = self.max_retries + 1
        for attempt in range(attempts):
            try:
                with urlrequest.urlopen(request, timeout=HP.Fetch.RELATION_HTTP_TIMEOUT_SECONDS) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urlerror.HTTPError as exc:
                try:
                    detail = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    detail = str(exc)
                retryable = exc.code in {429, 500, 502, 503, 504}
                if retryable and attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (attempt + 1))
                    continue
                raise RuntimeError(f"http_error:{exc.code}:{detail}") from exc
            except urlerror.URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (attempt + 1))
                    continue
                raise RuntimeError(f"network_error:{exc.reason}") from exc

        # Side-channel token/cost metering: record the usage block (if any) without
        # touching the str return value. payload is a dict on success.
        if self.meter is not None and isinstance(payload, dict):
            self.meter.record(self.model_id, payload.get("usage"))

        text = extract_openai_message_text(payload)
        return normalize_relation_label(text)


@dataclass
class BedrockRelationBackend(BaseRelationBackend):
    """Stage-B verifier backend over AWS Bedrock — the proposer!=verifier INDEPENDENCE backend that was
    designed but never wired in code (Stage-B shipped Gemini-batch only). The family resolver already
    folds Bedrock ids to their weight lineage (``us.anthropic.*`` -> ``claude``), so
    ``assert_distinct_model_family`` guards a Bedrock verifier exactly like any other model.

    The transport is INJECTABLE (``invoke``) so the code path is exercisable with ZERO Bedrock spend: a
    dry-run/mock passes a fake ``invoke``; production leaves it ``None`` and lazy-builds a boto3
    ``bedrock-runtime`` caller. boto3 is imported ONLY inside a live call, so this module (and every
    import of it) works with no boto3 installed — matching the current rate-locked, no-Bedrock window."""
    model_id: str
    region: str = "us-east-1"
    backend_name: str = "bedrock"
    invoke: Optional[Callable[[str, dict], dict]] = None
    max_retries: int = HP.Fetch.RELATION_MAX_RETRIES
    retry_backoff_seconds: float = HP.Fetch.RELATION_RETRY_BACKOFF_SECONDS
    meter: Optional[CostMeter] = None

    def _default_invoke(self, model_id: str, body: dict) -> dict:
        try:
            import boto3  # lazy: a REAL Bedrock call only — never needed for dry-run/mock
        except ImportError as exc:
            raise RuntimeError(
                "boto3 is required for a live Bedrock call (not for dry-run/mock — inject `invoke`)."
            ) from exc
        client = boto3.client("bedrock-runtime", region_name=self.region)
        resp = client.invoke_model(modelId=model_id, body=json.dumps(body))
        return json.loads(resp["body"].read())

    def predict_relation(
        self,
        *,
        sentence: str,
        microbe: str,
        disease: str,
        temperature: float = HP.Relation.BACKEND_TEMPERATURE,
        max_new_tokens: int = HP.Relation.BACKEND_MAX_NEW_TOKENS,
    ) -> str:
        system, user = _build_minerva_system_user(sentence=sentence, microbe=microbe, disease=disease)
        # Anthropic Messages API on Bedrock: system is a top-level field, not a message role.
        body = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": max_new_tokens,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        invoke = self.invoke or self._default_invoke
        payload = invoke(self.model_id, body)
        if self.meter is not None and isinstance(payload, dict):
            self.meter.record(self.model_id, payload.get("usage"))
        return normalize_relation_label(extract_bedrock_message_text(payload))


class HeuristicRelationBackend(BaseRelationBackend):
    backend_name = "heuristic"

    positive_markers = {
        "increase",
        "increased",
        "higher",
        "enriched",
        "associated with",
        "promotes",
        "elevated",
        "risk",
        "correlated",
        "positive",
    }
    negative_markers = {
        "decrease",
        "decreased",
        "lower",
        "reduced",
        "protective",
        "ameliorate",
        "inhibits",
        "negative",
        "inversely",
    }

    def predict_relation(
        self,
        *,
        sentence: str,
        microbe: str,
        disease: str,
        temperature: float = 0.7,
        max_new_tokens: int = 16,
    ) -> str:
        # temperature/max_new_tokens are accepted for interface compatibility.
        _ = temperature, max_new_tokens, microbe, disease
        text = sentence.lower()
        pos_hits = sum(1 for k in self.positive_markers if k in text)
        neg_hits = sum(1 for k in self.negative_markers if k in text)

        if pos_hits == 0 and neg_hits == 0:
            return UNRELATED
        if pos_hits > neg_hits:
            return POSITIVE
        if neg_hits > pos_hits:
            return NEGATIVE
        return UNRELATED


@dataclass
class HuggingFaceTextGenBackend(BaseRelationBackend):
    model_id: str
    model_family: str = "biomistral_7b"
    prompt_style: str = "minerva_upstream"
    device: str = "cpu"
    backend_name: str = "hf_textgen"

    def __post_init__(self) -> None:
        try:
            from transformers import pipeline  # type: ignore
        except ImportError as exc:
            raise RuntimeError("transformers is required for hf_textgen backend") from exc

        device_arg: int = -1
        if self.device.startswith("cuda"):
            device_arg = 0
        self._pipeline = pipeline(
            "text-generation",
            model=self.model_id,
            device=device_arg,
        )

    def _build_prompt(self, sentence: str, microbe: str, disease: str) -> str:
        if self.prompt_style == "minerva_upstream":
            system, user = _build_minerva_system_user(
                sentence=sentence,
                microbe=microbe,
                disease=disease,
            )
            return _format_chat_prompt(
                system=system,
                user=user,
                model_family=self.model_family,
            )

        return (
            "Given the sentence below, classify the relation between the microbe and disease as "
            "positive, negative, or unrelated. Return one label only.\n\n"
            f"Sentence: {sentence}\n"
            f"Microbe: {microbe}\n"
            f"Disease: {disease}\n"
            "Label:"
        )

    def predict_relation(
        self,
        *,
        sentence: str,
        microbe: str,
        disease: str,
        temperature: float = 0.7,
        max_new_tokens: int = 16,
    ) -> str:
        prompt = self._build_prompt(sentence, microbe, disease)
        output = self._pipeline(
            prompt,
            do_sample=True,
            temperature=temperature,
            max_new_tokens=max_new_tokens,
            return_full_text=False,
        )
        text = str(output[0].get("generated_text", ""))
        return normalize_relation_label(text)


def resolve_model_id(model_family: str, override_model_id: str | None = None) -> str:
    if override_model_id:
        return override_model_id
    if model_family in MODEL_FAMILY_MAP:
        return MODEL_FAMILY_MAP[model_family]
    return model_family


def build_backend(
    *,
    backend: str,
    model_family: str = "biomistral_7b",
    model_id: str | None = None,
    device: str = "cpu",
    api_base_url: str | None = None,
    api_key: str | None = None,
) -> BaseRelationBackend:
    if backend == "heuristic":
        return HeuristicRelationBackend()
    if backend == "hf_textgen":
        resolved = resolve_model_id(model_family, model_id)
        return HuggingFaceTextGenBackend(
            model_id=resolved,
            model_family=model_family,
            prompt_style="minerva_upstream",
            device=device,
        )
    if backend == "openai_compatible":
        if not api_base_url:
            raise RuntimeError("api_base_url is required for openai_compatible backend")
        resolved = resolve_model_id(model_family, model_id)
        return OpenAICompatibleRelationBackend(
            model_id=resolved,
            api_base_url=api_base_url,
            api_key=api_key,
        )
    if backend == "bedrock":
        resolved = resolve_model_id(model_family, model_id)
        return BedrockRelationBackend(model_id=resolved)
    raise ValueError(f"Unsupported backend: {backend}")


__all__ = [
    "POSITIVE",
    "NEGATIVE",
    "UNRELATED",
    "MODEL_FAMILY_MAP",
    "MINERVA_TEMPLATE_GENERAL_INSTRUCTION",
    "MINERVA_TEMPLATE_INSTRUCTION",
    "MINERVA_TEMPLATE_EVIDENCE",
    "build_minerva_prompt_messages",
    "format_prompt_for_model",
    "GEMINI_OPENAI_BASE_URL",
    "is_gemini_model_id",
    "is_gemini_openai_base_url",
    "build_openai_completion_url",
    "extract_openai_message_text",
    "extract_bedrock_message_text",
    "BaseRelationBackend",
    "OpenAICompatibleRelationBackend",
    "BedrockRelationBackend",
    "resolve_model_family",
    "assert_distinct_model_family",
    "ProposerVerifierCollusionError",
    "HeuristicRelationBackend",
    "HuggingFaceTextGenBackend",
    "normalize_relation_label",
    "resolve_model_id",
    "build_backend",
]
