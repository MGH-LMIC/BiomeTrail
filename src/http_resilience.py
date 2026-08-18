"""Unified resilient HTTP layer — stdlib-only (urllib).

Provides http_get_json and http_get_text with:
- True exponential backoff with jitter:
    delay = min(max_backoff, backoff_base ** attempt) * (0.5 + rng())
  With rng() -> 0.5 (injected in tests) the jitter factor is exactly 1.0,
  making delays precisely [base^0, base^1, base^2, ...] and deterministic.
- Retry on URLError unconditionally (transient connection issues).
- Retry on HTTPError ONLY for codes in retry_on_codes (429, 500, 502, 503, 504).
- Non-retryable HTTPError (e.g. 404) raises IMMEDIATELY with zero retries.
- respect_retry_after: if an HTTPError carries a Retry-After header (integer
  seconds), sleep at least that long on that attempt.
- logger.warning on each retry; logger.error + RAISE on final give-up.
- NEVER silently returns a falsy value on failure.

sleep and rng are injectable for fully deterministic tests (no monkeypatching).
_urlopen is injectable for unit tests (defaults to urllib.request.urlopen).
"""
from __future__ import annotations

import json
import logging
import random
import time
from typing import Callable
from urllib import error as urlerror
from urllib import request as urlrequest

from src.hyperparams_config import HP

logger = logging.getLogger(__name__)

_DEFAULT_RETRY_CODES = frozenset({429, 500, 502, 503, 504})
_UA = "sanomap-metabolome-hub/0.1 (metabolite-receptor spine grounding)"


def _compute_delay(
    attempt: int,
    backoff_base: float,
    max_backoff: float,
    rng: Callable[[], float],
) -> float:
    """Exponential backoff with full jitter: delay = min(max, base^attempt) * (0.5 + rng()).

    With rng() -> 0.5 the jitter factor is exactly 1.0 -> delay == base^attempt.
"""
    raw = min(max_backoff, backoff_base ** attempt)
    return raw * (0.5 + rng())


def _get_retry_after(exc: urlerror.HTTPError) -> float | None:
    """Extract Retry-After seconds from an HTTPError header, or None."""
    try:
        val = exc.hdrs.get("Retry-After") if exc.hdrs else None
        if val is not None:
            return float(val)
    except (ValueError, AttributeError):
        pass
    return None


def _resilient_fetch(
    url: str,
    *,
    accept: str,
    timeout: int,
    max_retries: int,
    backoff_base: float,
    max_backoff: float,
    retry_on_codes: frozenset,
    respect_retry_after: bool,
    sleep: Callable[[float], None],
    rng: Callable[[], float],
    logger: logging.Logger,
    _urlopen: Callable,
) -> bytes:
    """Core retry loop. Returns raw response bytes or raises on final failure."""
    last: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            req = urlrequest.Request(
                url,
                headers={"User-Agent": _UA, "Accept": accept},
            )
            with _urlopen(req, timeout=timeout) as resp:
                return resp.read()

        except urlerror.HTTPError as exc:
            if exc.code not in retry_on_codes:
                # Non-retryable (e.g. 404) — raise immediately, no backoff.
                raise

            last = exc
            if attempt < max_retries:
                delay = _compute_delay(attempt, backoff_base, max_backoff, rng)
                if respect_retry_after:
                    ra = _get_retry_after(exc)
                    if ra is not None:
                        delay = max(delay, ra)
                logger.warning(
                    "http_resilience: retry %d/%d for %s after %s (%.1fs)",
                    attempt + 1, max_retries, url, type(exc).__name__, delay,
                )
                sleep(delay)
            else:
                logger.error(
                    "http_resilience: giving up after %d retries for %s — last error: %s",
                    max_retries, url, exc,
                )
                raise

        except urlerror.URLError as exc:
            last = exc
            if attempt < max_retries:
                delay = _compute_delay(attempt, backoff_base, max_backoff, rng)
                logger.warning(
                    "http_resilience: retry %d/%d for %s after %s (%.1fs)",
                    attempt + 1, max_retries, url, type(exc).__name__, delay,
                )
                sleep(delay)
            else:
                logger.error(
                    "http_resilience: giving up after %d retries for %s — last error: %s",
                    max_retries, url, exc,
                )
                raise

    # Unreachable: the loop either returns bytes or raises in every branch above.
    raise last if last else RuntimeError("http_resilience: unreachable")


def http_get_json(
    url: str,
    *,
    timeout: int = HP.Fetch.RESILIENT_TIMEOUT_SECONDS,
    max_retries: int = HP.Fetch.RESILIENT_MAX_RETRIES,
    backoff_base: float = HP.Fetch.RESILIENT_BACKOFF_BASE,
    max_backoff: float = HP.Fetch.RESILIENT_MAX_BACKOFF,
    retry_on_codes: frozenset = _DEFAULT_RETRY_CODES,
    respect_retry_after: bool = HP.Fetch.RESILIENT_RESPECT_RETRY_AFTER,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    logger: logging.Logger = logger,
    _urlopen: Callable = urlrequest.urlopen,
) -> dict:
    """Fetch URL and parse JSON. Raises on failure — never returns a falsy value."""
    raw = _resilient_fetch(
        url,
        accept="application/json",
        timeout=timeout,
        max_retries=max_retries,
        backoff_base=backoff_base,
        max_backoff=max_backoff,
        retry_on_codes=retry_on_codes,
        respect_retry_after=respect_retry_after,
        sleep=sleep,
        rng=rng,
        logger=logger,
        _urlopen=_urlopen,
    )
    return json.loads(raw.decode("utf-8"))


def http_get_text(
    url: str,
    *,
    timeout: int = HP.Fetch.RESILIENT_TIMEOUT_SECONDS,
    max_retries: int = HP.Fetch.RESILIENT_MAX_RETRIES,
    backoff_base: float = HP.Fetch.RESILIENT_BACKOFF_BASE,
    max_backoff: float = HP.Fetch.RESILIENT_MAX_BACKOFF,
    retry_on_codes: frozenset = _DEFAULT_RETRY_CODES,
    respect_retry_after: bool = HP.Fetch.RESILIENT_RESPECT_RETRY_AFTER,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    logger: logging.Logger = logger,
    _urlopen: Callable = urlrequest.urlopen,
) -> str:
    """Fetch URL and decode as UTF-8 text. Raises on failure — never returns a falsy value."""
    raw = _resilient_fetch(
        url,
        accept="*/*",
        timeout=timeout,
        max_retries=max_retries,
        backoff_base=backoff_base,
        max_backoff=max_backoff,
        retry_on_codes=retry_on_codes,
        respect_retry_after=respect_retry_after,
        sleep=sleep,
        rng=rng,
        logger=logger,
        _urlopen=_urlopen,
    )
    return raw.decode("utf-8", errors="ignore")
