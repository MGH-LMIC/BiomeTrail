"""Real token metering + cost logging for OpenAI-compatible backends.

Friction this fixes: a smoke test unexpectedly cost ~$7-8 because the code discarded
the ``usage`` block ({prompt_tokens, completion_tokens, total_tokens}) every
OpenAI-compatible response carries. ``CostMeter`` records that block as a SIDE-CHANNEL
(it never alters a backend's return value) so spend is measured, not guessed.

Safety posture (never silently wrong):
  * Unknown model id -> price 0.0 AND ``has_unpriced_calls`` flag set (tokens still
    counted) so a cost of 0 is visibly "unpriced", not falsely "free".
  * Missing/None usage -> the call is still counted, 0 tokens added, and
    ``missing_usage_calls`` is incremented so under-counting is visible.

Prices are keyed by model-id PREFIX (startswith) so versioned/suffixed ids
(e.g. ``gpt-oss-120b-0125``) still resolve. Every price is overridable via
constructor args (``price_table`` for a full override, or
``price_input``/``price_output`` to override the ACTIVE cost basis entry).

COST BASIS: the active basis is the AWS Bedrock verifier ``gpt-oss-120b``.
Gemini is RETIRED and will never run — its entry is kept HISTORICAL-ONLY so a past run can
still be repriced, and ``price_input``/``price_output`` no longer target it.
"""
from __future__ import annotations

from typing import Optional

from src.hyperparams_config import HP

# --- ACTIVE cost basis: AWS Bedrock gateway, gpt-oss-120b -------------------------------------
# Per-1M-token USD, matching the rates used by scripts/run_validator_bedrock_eval.py PRICE and
# scripts/run_validator_bakeoff.py. This is the Stage-B / validator cost basis.
ACTIVE_COST_MODEL = "gpt-oss-120b"
_GPT_OSS_120B_INPUT_PER_1M = 0.15
_GPT_OSS_120B_OUTPUT_PER_1M = 0.60

# --- Historical only: gemini (RETIRED 2026-07-19) ----------------------------------------------
# The evidence graph does NOT use Gemini; no run path resolves to it. These rates (operator-confirmed
# 2026-06-16) exist SOLELY so an already-recorded Gemini run can be repriced by explicitly
# passing HISTORICAL_GEMINI_PRICE_TABLE as ``price_table``. They are NOT in the default table,
# so a fresh estimate cannot pick them up.
_GEMINI_35_FLASH_INPUT_PER_1M = 1.50
_GEMINI_35_FLASH_OUTPUT_PER_1M = 9.00
HISTORICAL_GEMINI_PRICE_TABLE: dict[str, dict[str, float]] = {
    "gemini-3.5-flash": {
        "input_per_1m": _GEMINI_35_FLASH_INPUT_PER_1M,
        "output_per_1m": _GEMINI_35_FLASH_OUTPUT_PER_1M,
    },
}


class CostMeter:
    """Accumulates token usage + estimated cost across backend calls (side-channel)."""

    # Default price table, keyed by model-id PREFIX. Values are USD per 1M tokens.
    # Gemini is deliberately ABSENT (retired 2026-07-19) — see HISTORICAL_GEMINI_PRICE_TABLE.
    # An id with no entry costs 0.0 AND sets has_unpriced_calls, so it is visibly unpriced.
    PRICE_TABLE: dict[str, dict[str, float]] = {
        ACTIVE_COST_MODEL: {
            "input_per_1m": _GPT_OSS_120B_INPUT_PER_1M,
            "output_per_1m": _GPT_OSS_120B_OUTPUT_PER_1M,
        },
        # the Bedrock gateway's fully-qualified id for the same model
        "openai.gpt-oss-120b": {
            "input_per_1m": _GPT_OSS_120B_INPUT_PER_1M,
            "output_per_1m": _GPT_OSS_120B_OUTPUT_PER_1M,
        },
    }

    def __init__(
        self,
        price_table: Optional[dict[str, dict[str, float]]] = None,
        batch_discount: float = HP.Cost.BATCH_DISCOUNT,  # was 1.0
        price_input: Optional[float] = None,
        price_output: Optional[float] = None,
    ) -> None:
        # Copy so a caller-supplied / default table is never mutated in place.
        base = price_table if price_table is not None else self.PRICE_TABLE
        self.price_table: dict[str, dict[str, float]] = {
            k: dict(v) for k, v in base.items()
        }
        # price_input / price_output override the ACTIVE cost-basis entry (gpt-oss-120b, the
        # Bedrock verifier) so the common "I know today's price" case needs no full table.
        # RETIRED 2026-07-19: this used to target the gemini-3.5-flash entry.
        if price_input is not None or price_output is not None:
            entry = self.price_table.setdefault(
                ACTIVE_COST_MODEL, {"input_per_1m": 0.0, "output_per_1m": 0.0}
            )
            if price_input is not None:
                entry["input_per_1m"] = float(price_input)
            if price_output is not None:
                entry["output_per_1m"] = float(price_output)
        self.batch_discount = float(batch_discount)
        self.reset()

    def reset(self) -> None:
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.reasoning_tokens = 0
        self.total_tokens = 0
        self.est_cost_usd = 0.0
        self.missing_usage_calls = 0
        self.has_unpriced_calls = False

    def _price_for(self, model_id: str) -> Optional[dict[str, float]]:
        """Longest-prefix match so a more specific key wins over a shorter one."""
        best_key = None
        for key in self.price_table:
            if model_id.startswith(key) and (best_key is None or len(key) > len(best_key)):
                best_key = key
        return self.price_table[best_key] if best_key is not None else None

    def record(self, model_id: str, usage: Optional[dict]) -> None:
        """Record one backend call. ``usage`` is the response's ``usage`` block (or None).

        Always increments the call count. Missing/None usage adds 0 tokens and bumps
        ``missing_usage_calls``. An unknown model id costs 0 but sets
        ``has_unpriced_calls`` (tokens are still counted)."""
        self.calls += 1

        usage_was_dict = isinstance(usage, dict)
        if not usage_was_dict:
            usage = {}

        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        raw_total = usage.get("total_tokens")
        total = int(raw_total) if raw_total is not None else (in_tok + out_tok)

        # REASONING-MODEL CORRECTNESS (gpt-oss-120b and other reasoning models):
        # thinking tokens are BILLED as output but reported OUTSIDE completion_tokens —
        # observed prompt=55, completion=2, total=244 (187 reasoning tokens). Billing output
        # on completion_tokens alone undercounts ~95x. So billable output = (total - prompt) =
        # visible completion + hidden reasoning. BUT (total - prompt) is only DERIVABLE when
        # prompt_tokens is present; for a TOTAL-ONLY response shape we cannot split input vs
        # output, so we do NOT attribute `total` to the output rate (that would OVER-charge
        # ~6x at $9 vs $1.5/1M) — we bill on completion only and flag missing-usage (honest
        # under-count, matching the warning direction).
        has_prompt = "prompt_tokens" in usage
        reasoning = max(0, total - in_tok - out_tok) if has_prompt else 0
        billable_output = out_tok + reasoning  # == total - in_tok when total >= in+out

        # total_tokens DISPLAY must never under-report what we actually counted: a malformed
        # total < prompt+completion would otherwise corrupt the summary and make an auditor
        # distrust the (correct) cost.
        counted_total = max(total, in_tok + out_tok + reasoning)

        # Under-count is visible: a None/non-dict block OR a present-but-empty dict
        # (no token fields) both bump missing_usage_calls (counted once each).
        if not usage_was_dict or ("prompt_tokens" not in usage and "completion_tokens" not in usage):
            self.missing_usage_calls += 1

        self.prompt_tokens += in_tok
        self.completion_tokens += out_tok
        self.reasoning_tokens += reasoning
        self.total_tokens += counted_total

        price = self._price_for(model_id)
        if price is None:
            self.has_unpriced_calls = True
            return

        # price.get(...) so a partial price_table (e.g. input-only) cannot KeyError mid-run.
        incremental = (
            in_tok / 1e6 * price.get("input_per_1m", 0.0)
            + billable_output / 1e6 * price.get("output_per_1m", 0.0)
        ) * self.batch_discount
        self.est_cost_usd += incremental

    def summary(self) -> dict:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "billable_output_tokens": self.completion_tokens + self.reasoning_tokens,
            "total_tokens": self.total_tokens,
            "est_cost_usd": round(self.est_cost_usd, 6),
            "batch_discount": self.batch_discount,
            "missing_usage_calls": self.missing_usage_calls,
            "has_unpriced_calls": self.has_unpriced_calls,
        }
