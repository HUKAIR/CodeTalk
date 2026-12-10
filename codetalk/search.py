"""主题级内容召回(零-LLM,确定性接地):不带 file target,在整个仓里找『当初为什么』。

对位 N=2 问卷里用户反复 grep 跨文件找 why 的痛:ask/blame 都是 file-targeted,
本入口给 FTS 内容召回(cache.search_narratives)配真实消费者——返回真实 commit 的
why/决策/原话锚点,**不让 LLM 重述**(护城河:对抗 AI 反推式幻觉)。

collect_topic_hits 返回结构化命中(供 retrieval/web 既渲染成喂 LLM 的材料、又 id 化进
citations,同源不变式);topic_search 在其上做零-LLM 文本渲染。渲染复用 ask 的
确定性 evidence/test/pr 锚点格式器(同一套接地口径,不重写)。
"""
import json
import re
import sqlite3

from . import conversation
from .ask import format_evidence, format_pr_refs, format_test_refs
from .config import redact_data, redact_secrets
from .gitlog import (collect_commit_files, commit_meta, merge_breadcrumbs,
                     parse_breadcrumbs, parse_rejected)

from .source_health import (contains_replacement_text, git_history_health,
                            narrative_cache_health, read_cached_narrative)

RESULT_LIMIT = 8
_CJK = re.compile(r"[一-鿿]")


def split_terms(question):
    """关键词切分 + 阈值:含 CJK 的词最低 2 字符,纯 ASCII 维持 3。→ 小写 term 列表。"""
    return [t.lower() for t in (question or "").split()
            if len(t) >= (2 if _CJK.search(t) else 3)]


def collect_breadcrumb_hits(project_path, question):
    """Keep the two-value interface used by the reading room and text output."""
    hits, noted, _error = _collect_breadcrumb_hits(project_path, question)
    return hits, noted


def _collect_breadcrumb_hits(project_path, question):
    """零-LLM 逐字检索:关键词命中在 Vibe-Decision/Watch/Rejected 行内 → tier
    "breadcrumb";只命中在 subject/body 其他位置 → tier "text"(摘录命中行)。同一
    commit 只按最高级列一次。大小写不敏感子串匹配,不读 LLM 富集缓存。
    → (hits:面包屑在前、各级内新→旧, 带记录的 commit 数, Git 错误);
    非 git 仓/无有效 term 容错降级。"""
    terms = split_terms(question)
    commits, err = collect_commit_files(project_path)
    if err:
        return [], 0, err
    noted, bc_hits, text_hits = 0, [], []
    for c in commits:
        decs, watches = parse_breadcrumbs(c["body"])
        lines = ([("Vibe-Decision", t) for t in decs]
                 + [("Vibe-Watch", t) for t in watches]
                 + [("Vibe-Rejected", t) for t in parse_rejected(c["body"])])
        if lines:
            noted += 1
        hit = {"sha": c["sha"], "date": c["date"].date().isoformat(),
               "subject": c["subject"]}
        matched = [(kind, text) for kind, text in lines
                   if any(term in text.lower() for term in terms)]
        if matched:
            bc_hits.append({**hit, "tier": "breadcrumb", "lines": matched})
            continue                                # 最高级命中,不再列提交原文级
        excerpt = next((ln.strip() for ln in [c["subject"], *c["body"].splitlines()]
                        if terms and any(t in ln.lower() for t in terms)), None)
        if excerpt is not None:
            text_hits.append({**hit, "tier": "text", "lines": [("摘录", excerpt)]})
    bc_hits.reverse(); text_hits.reverse()          # collect 旧→新;各级内新在前
    return bc_hits + text_hits, noted, None


def render_breadcrumb_hit(hit):
    """单个 git 逐字命中 → 确定性文本块:分级源标注 + SHA 短码 + 日期 + 主题 +
    原样 Vibe-* 行(面包屑级)或命中行摘录(提交原文级)。"""
    label = "[面包屑·逐字]" if hit["tier"] == "breadcrumb" else "[提交原文·逐字]"
    lines = [f"{label} [{hit['sha'][:7]}] {hit['date']} {hit['subject']}"]
    lines += [f"  {kind}: {text}" for kind, text in hit["lines"]]
    return "\n".join(lines)


def _no_hit(noted):
    """空态分因指路:仓里根本没有 Vibe-* 记录 → 指 install-agent-seed/demo;
    有记录但全部 commit message 都没命中 → 建议换词(并说明阈值)。"""
    if noted:
        return (f"没有命中:全部 commit message(含 {noted} 个带 Vibe-* 决策记录的)"
                "都不含本次关键词,叙事缓存也没有相关内容。\n"
                "试试换个关键词(子串匹配;含中文的词 ≥2 字符,纯英文 ≥3)。")
    return ("没有命中:这个仓库还没有任何 Vibe-* 决策记录,叙事缓存也没有相关内容。\n"
            "先跑 codetalk install-agent-seed 让后续提交自动留决策记录,"
            "或 codetalk demo 30 秒看有记录时的真实效果。")


def _fts_readable(cache, project):
    """Distinguish a healthy zero-result FTS read from a swallowed failure."""
    state = getattr(cache, "fts_ok", None)
    if state is not True:
        return state is not False
    conn = getattr(cache, "conn", None)
    if not isinstance(conn, sqlite3.Connection):
        return False
    try:
        conn.execute(
            "SELECT narrative_fts.sha FROM narrative_fts "
            "WHERE narrative_fts MATCH ? "
            "AND (narrative_fts.sha IN "
            "(SELECT sha FROM commit_narratives WHERE project=?) "
            "OR narrative_fts.sha IN "
            "(SELECT 'conv:'||turn_id FROM web_conversations WHERE project=?)) "
            "LIMIT 1",
            ('"aaa"', project, project),
        ).fetchone()
    except sqlite3.Error:
        return False
    return True


def collect_topic_hits_with_health(cache, project_path, question):
    """Return hits, consulted-source health, and a generic required-source error."""
    project = str(project_path)
    try:
        keys = cache.search_narratives(
            question, project, limit=RESULT_LIMIT + 1,
        )
        if not keys and not _fts_readable(cache, project):
            raise OSError("required search index unavailable")
    except Exception:
        health = [narrative_cache_health(
            1, 0, ["cache_lookup_failed"], required=True,
        )]
        return [], health, "缓存查询失败"
    truncated = len(keys) > RESULT_LIMIT
    keys = keys[:RESULT_LIMIT]
    hits = []
    cache_reasons = ["cache_result_limit_reached"] if truncated else []
    git_queried = git_completed = 0
    git_reasons = []
    for key in keys:
        if conversation.is_conv_key(key):           # 反哺:落库的讨论也是接地源
            try:
                turn = conversation.get_turn(cache, conversation.turn_id_of(key))
            except Exception:
                turn = None
                cache_reasons.append("cache_lookup_failed")
            if turn and not isinstance(turn.get("text"), str):
                cache_reasons.append("malformed_cache_record")
                continue
            if turn:
                hits.append({"sha": key, "kind": "conversation", "text": turn["text"],
                             "why": "", "decisions": [], "rejected": [], "evidence": [],
                             "test_refs": [], "pr_refs": []})
            continue
        narrative, cache_reason = read_cached_narrative(cache, key)
        if cache_reason:
            cache_reasons.append(cache_reason)
            continue
        narrative = narrative or {}
        git_queried += 1
        try:                                        # 决策/否决备选 = 叙事 ∪ commit 面包屑(去重)
            decs, _risks, rej = merge_breadcrumbs(narrative, project_path, key, strict=True)
        except Exception:                           # noqa: BLE001 非 git/派生键 → 纯叙事
            git_reasons.append("history_lookup_failed")
            decs = narrative.get("decisions") or []
            rej = narrative.get("rejected") or []
        date, subject = commit_meta(project_path, key)
        if date:
            git_completed += 1
            if contains_replacement_text((subject, decs, rej)):
                git_reasons.append("git_data_replaced")
        else:
            git_reasons.append("history_lookup_failed")
        hits.append({"sha": key, "kind": "commit", "text": "",
                     "why": narrative.get("why") or "", "decisions": decs,
                     "rejected": rej,
                     "evidence": narrative.get("evidence") or [],
                     "test_refs": narrative.get("test_refs") or [],
                     "pr_refs": narrative.get("pr_refs") or []})
    cache_health = narrative_cache_health(
        1, len(hits), cache_reasons,
        required=True,
    )
    health = [cache_health]
    if git_queried:
        health.append(git_history_health(
            git_completed, git_reasons,
            unavailable=not git_completed and bool(git_reasons), required=False,
        ))
    error = "缓存查询失败" if cache_health["status"] == "unavailable" else None
    return hits, health, error


def collect_topic_hits(cache, project_path, question):
    """Backward-compatible soft collector for grounding and web consumers."""
    hits, _health, _error = collect_topic_hits_with_health(
        cache, project_path, question,
    )
    return hits


def render_hit(hit):
    """单个结构化命中 → 确定性文本块(零 LLM):sha 短码 + why + 决策 + 原话/测试/PR 锚点。
    对话命中渲染成「[你的讨论] text」。供 topic_search 与 retrieval 的材料文本共用。"""
    if hit["kind"] == "conversation":
        return f"[你的讨论] {hit['text']}"
    lines = [f"[{hit['sha'][:7]}]"]
    if hit["why"]:
        lines.append(f"  意图:{hit['why']}")
    for dec in hit["decisions"]:
        lines.append(f"  决策:{dec}")
    for rej in hit.get("rejected") or []:
        lines.append(f"  否决备选(曾放弃):{rej}")
    for block in (format_evidence(hit["evidence"]), format_test_refs(hit["test_refs"]),
                  format_pr_refs(hit["pr_refs"])):
        if block:                                   # 锚点块缩进进该 commit 段
            lines.append("  " + block.replace("\n", "\n  "))
    return "\n".join(lines)


def topic_search(cache, project_path, question):
    """主题级零-LLM 召回入口:逐字面包屑检索 ∪ 富集/对话召回,分源标注合并输出。
    无命中→分因指路。返回纯文本;出口统一脱敏(header 回显原 question,与 MCP 同口径)。"""
    bc_hits, noted = collect_breadcrumb_hits(project_path, question)
    hits = collect_topic_hits(cache, project_path, question)
    if not bc_hits and not hits:
        return _no_hit(noted)
    header = (f"# 主题召回:{question}(命中 {len(bc_hits) + len(hits)} 条,零 LLM;"
              "固定排序:面包屑逐字 → 提交原文逐字 → 叙事)\n")
    blocks = [render_breadcrumb_hit(h) for h in bc_hits]
    blocks += [render_hit(h) if h["kind"] == "conversation"
               else "[叙事·LLM生成] " + render_hit(h) for h in hits]
    return redact_secrets(header + "\n\n".join(blocks))


def topic_search_json(cache, project_path, question):
    """Three-tier agent search; retain the required-cache failure contract."""
    hits, health, error = collect_topic_hits_with_health(
        cache, project_path, question,
    )
    if error:
        return None, error
    bc_hits, _noted, git_error = _collect_breadcrumb_hits(project_path, question)
    prior = next((h for h in health if h["source"] == "git_history"), None)
    reasons = list(prior["reason_codes"]) if prior else []
    if git_error:
        reasons.append("history_lookup_failed")
    if contains_replacement_text(bc_hits):
        reasons.append("git_data_replaced")
    # A successful scan with zero matches is still a successful source read.
    # Failed cached-SHA attribution must remain visible alongside that scan.
    history = git_history_health(
        len(bc_hits) + (prior["item_count"] if prior else 0), reasons,
        unavailable=bool(git_error) and (prior is None or prior["status"] == "unavailable"),
        required=False,
    )
    health = [h for h in health if h["source"] != "git_history"] + [history]
    results = bc_hits + [{**hit, "tier": "narrative"} for hit in hits]
    payload = redact_data({
        "schema_version": 1, "question": question, "results": results,
        "source_health": health,
    })
    return json.dumps(payload, ensure_ascii=False), None
