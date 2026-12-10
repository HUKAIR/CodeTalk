"""Small, deterministic contract for operation-scoped source health."""

STATUSES = ("complete", "degraded", "unavailable")
REASON_CODES = (
    "history_lookup_failed", "cache_result_limit_reached", "git_data_replaced",
    "malformed_cache_record", "cache_lookup_failed",
)
MAX_REASONS = 8
MAX_TEXT = 240


def build_source_health(
    source,
    *,
    queried=True,
    required,
    status="complete",
    item_count=0,
    reason_codes=(),
    claim_limitation="",
    next_action,
):
    """Build one consulted-source entry; return None when it was not queried."""
    if not queried:
        return None
    reasons = list(dict.fromkeys(reason_codes))
    checks = (
        (isinstance(source, str) and 0 < len(source) <= 64, "invalid source"),
        (type(required) is bool and status in STATUSES, "invalid source health state"),
        (type(item_count) is int and item_count >= 0, "invalid item_count"),
        (len(reasons) <= MAX_REASONS and all(r in REASON_CODES for r in reasons),
         "invalid reason_codes"),
        (isinstance(claim_limitation, str) and len(claim_limitation) <= MAX_TEXT,
         "invalid claim_limitation"),
        (isinstance(next_action, str) and 0 < len(next_action) <= MAX_TEXT,
         "invalid next_action"),
        (status != "complete" or not (reasons or claim_limitation),
         "complete source cannot have limitations"),
        (status == "complete" or bool(reasons and claim_limitation),
         "limited source requires reasons and limitation"),
        (status != "unavailable" or not item_count,
         "unavailable source cannot report items"),
    )
    for valid, message in checks:
        if not valid:
            raise ValueError(message)
    reasons.sort(key=REASON_CODES.index)
    result = {
        "source": source, "queried": True, "required": required,
        "status": status, "item_count": item_count, "reason_codes": reasons,
        "claim_limitation": claim_limitation,
    }
    result["next_action"] = next_action
    return result
