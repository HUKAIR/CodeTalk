"""Operation-scoped health for local search sources."""

from .source_health_cache import read_cached_narrative
from .source_health_contract import build_source_health


def contains_replacement_text(value):
    """Whether decoded external Git data contains U+FFFD replacement text."""
    if isinstance(value, str):
        return "\ufffd" in value
    if isinstance(value, dict):
        return any(contains_replacement_text(k) or contains_replacement_text(v) for k, v in value.items())
    if isinstance(value, (list, tuple, set)):
        return any(contains_replacement_text(item) for item in value)
    return False


def git_history_health(item_count, reasons=(), *, unavailable=False, required=True):
    """Build the shared required Git-history entry without exposing Git errors."""
    reasons = list(dict.fromkeys(reasons))
    status = "unavailable" if unavailable else "degraded" if reasons else "complete"
    limitation = (
        "Git history could not be read for the requested operation."
        if unavailable else
        "Git attribution may be broader, bounded, incomplete, or text-lossy."
        if reasons else "")
    action = (
        "Verify the repository and requested target, then retry."
        if unavailable
        else "Inspect Git history directly before relying on exact attribution."
        if reasons
        else "Review the recovered Git history."
    )
    return build_source_health(
        "git_history", required=required, status=status,
        item_count=0 if unavailable else item_count, reason_codes=reasons,
        claim_limitation=limitation, next_action=action,
    )


def narrative_cache_health(queried, item_count, reasons=(), *, required=False):
    """Build cache health; a source never queried is omitted."""
    if not queried:
        return None
    reasons = list(dict.fromkeys(reasons))
    status = "unavailable" if reasons and not item_count else "degraded" if reasons else "complete"
    return build_source_health(
        "narrative_cache", required=required, status=status,
        item_count=item_count, reason_codes=reasons,
        claim_limitation=("Cached narratives may be missing from the result." if reasons else ""),
        next_action=(
            "Repair or regenerate the local narrative cache." if reasons else
            "Review any cached narratives returned by this operation."),
    )
