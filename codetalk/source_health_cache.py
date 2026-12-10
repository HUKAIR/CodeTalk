"""Read-only cache fallback and bounded narrative validation."""

import sqlite3


_TEXT_FIELDS = ("what", "why", "answer", "unsure")
_TEXT_LIST_FIELDS = ("decisions", "risks", "open_loops", "rejected", "cited_shas")
_RECORD_SCHEMAS = (
    ("evidence", ("session_id", "source", "ts", "confidence"),
     ("prompts", "excerpts")),
    ("test_refs", ("path",), ("names",)),
    ("pr_refs", ("url", "title", "body", "snippet"), ()),
)


def _valid_text(value):
    return value is None or isinstance(value, str)


def _valid_text_list(value):
    return value is None or (
        isinstance(value, list)
        and all(isinstance(item, str) for item in value)
    )


def _valid_records(value, text_fields=(), list_fields=()):
    if value is None:
        return True
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        return False
    return all(
        all(_valid_text(record.get(key)) for key in text_fields)
        and all(_valid_text_list(record.get(key)) for key in list_fields)
        for record in value
    )


def _valid_cached_narrative(value):
    if not isinstance(value, dict):
        return False
    if (not all(_valid_text(value.get(key)) for key in _TEXT_FIELDS)
            or not all(_valid_text_list(value.get(key))
                       for key in _TEXT_LIST_FIELDS)):
        return False
    if any(not _valid_records(value.get(field), texts, lists)
           for field, texts, lists in _RECORD_SCHEMAS):
        return False
    if any(type(ref.get("number")) not in (int, str, type(None))
           for ref in (value.get("pr_refs") or [])):
        return False
    nodes, edges = value.get("nodes"), value.get("edges")
    node_fields = ("id", "date", "subject", "text", "kind", "badge")
    if (nodes is None) != (edges is None):
        return False
    if nodes is not None and (
        not _valid_records(nodes, node_fields)
        or any(
            type(node.get("ts")) is not int
            or not all(isinstance(node.get(key), str) for key in node_fields)
            for node in nodes
        )
    ):
        return False
    return edges is None or (
        _valid_records(edges, ("from", "to"))
        and all(
            all(isinstance(edge.get(key), str) for key in ("from", "to"))
            for edge in edges
        )
    )


def read_cached_narrative(cache, key):
    """Read a narrative and distinguish a clean miss from a malformed row."""

    try:
        value = cache.get_narrative(key)
    except Exception:  # cache is an external local-data boundary
        return None, "cache_lookup_failed"
    if value is not None:
        if _valid_cached_narrative(value):
            return value, None
        return None, "malformed_cache_record"
    # Cache.get_narrative intentionally collapses malformed JSON to a miss;
    # this bounded existence probe is required to distinguish corruption.
    conn = getattr(cache, "conn", None)
    if not isinstance(conn, sqlite3.Connection):
        return None, None
    try:
        row = conn.execute(
            "SELECT 1 FROM commit_narratives WHERE sha=?", (key,),
        ).fetchone()
    except sqlite3.Error:
        return None, "cache_lookup_failed"
    return None, "malformed_cache_record" if row else None
