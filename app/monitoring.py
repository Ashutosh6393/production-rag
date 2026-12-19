"""Safe alert messages for search and model-provider calls."""

import logging

from openai import APIStatusError

logger = logging.getLogger(__name__)
_SPEND_LIMIT_CODES = ("api_key_spend_limit_exceeded", "billing_hard_limit_reached", "insufficient_quota")


def report_openai_spend_limit(error: Exception, *, operation: str) -> None:
    """Check error codes without logging questions or the provider response."""
    if isinstance(error, APIStatusError) and (
        error.code in _SPEND_LIMIT_CODES or error.type == "insufficient_quota"
    ):
        logger.warning("alert=openai_spend_limit operation=%s", operation)


def report_search_time(*, scope: str, seconds: float, threshold: float) -> None:
    if seconds >= threshold:
        logger.warning("alert=slow_search scope=%s seconds=%.3f threshold_seconds=%g", scope, seconds, threshold)
