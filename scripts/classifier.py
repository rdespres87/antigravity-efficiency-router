from __future__ import annotations

import re
import unicodedata
from typing import Any

H5 = 5 * 3600
D7 = 7 * 86400

_CONTINUATION = re.compile(
    r"^(?:ok|okay|yes|yep|continue|proceed|go ahead|do it|fix it|run it|sure|"
    r"oui|ouais|d'accord|vas-y|vas y|continuer|lance|fais-le|fais le|"
    r"suivant|go|parfait|valide|option [1-3]|[1-3]\b)",
    re.IGNORECASE | re.UNICODE,
)

_T3 = re.compile(
    r"(?:architect|design|security|vulnerab|race cond|concurren|deadlock|"
    r"memory leak|optimi[sz]|migrat|root cause|trade-?off|best approach|"
    r"scalab|strategy|how should|\baudit\b|"
    r"conception|conçois|sécurité|vulnérabilit|concurrence|fuite mémoire|"
    r"cause racine|stratégie|arbitrage|\bgrille\b)",
    re.IGNORECASE | re.UNICODE,
)

_T2 = re.compile(
    r"(?:implement|\badd\b|build|create|\bfix|\bbug\b|error|feature|refactor|"
    r"implément|ajoute|créer?|construis|corrig|erreur|fonctionnalit|"
    r"débogue|debug|tests? unitaires?)",
    re.IGNORECASE | re.UNICODE,
)

_T1 = re.compile(
    r"(?:search|find|grep|where|summar|translat|convert|\blist\b|rename|"
    r"format|\blogs?\b|research|"
    r"cherche|trouve|où est|résume|traduis|convertis|\bliste\b|renomme|"
    r"formate|compare|vérifie|inspecte|explique)",
    re.IGNORECASE | re.UNICODE,
)


def classify(model: str, cfg: dict[str, Any]) -> str:
    raw = (model or "").strip()
    aliases = cfg.get("aliases", {})
    if raw in aliases:
        return aliases[raw]
    low = raw.lower()
    for name, bucket in cfg["buckets"].items():
        for pat in bucket.get("patterns", []):
            if re.search(pat, low):
                return name
    return "unknown"


def raw_classify(text: str) -> int:
    if not text:
        return 0
    norm = unicodedata.normalize("NFC", text)
    if _T3.search(norm):
        s = 3
    elif _T2.search(norm):
        s = 2
    elif _T1.search(norm):
        s = 1
    else:
        s = 0 if len(norm) < 40 else 1
    if s in (1, 2) and (len(norm) > 1500 or norm.count("```") >= 2):
        s += 1
    return s


def classify_task(curr_text: str, prev_text: str = "", prev_tier: str = "") -> str:
    if not curr_text:
        return "T?"
    norm = unicodedata.normalize("NFC", curr_text)
    score = raw_classify(norm)
    if score <= 1 and len(norm) < 40 and _CONTINUATION.search(norm.strip()):
        if prev_text:
            prev_score = raw_classify(prev_text)
            if prev_score >= 2:
                return f"T{prev_score}(ctx)"
        if prev_tier and (prev_tier.startswith("T2") or prev_tier.startswith("T3")):
            return f"{prev_tier}(ctx)"
    return f"T{score}"


def window_usage(
    entries: list[dict[str, Any]],
    bucket: str,
    now: float,
    *,
    h5: int = H5,
    d7: int = D7,
) -> dict[str, int]:
    t5 = 0
    t7 = 0
    n5 = 0
    n7 = 0
    for e in entries:
        if e.get("bucket") != bucket:
            continue
        age = now - e.get("ts", 0)
        tok = e.get("tok", 0)
        if age <= d7:
            t7 += tok
            n7 += 1
        if age <= h5:
            t5 += tok
            n5 += 1
    return {"t5": t5, "t7": t7, "n5": n5, "n7": n7}


def level_for(
    u: dict[str, int],
    bcfg: dict[str, Any],
    cfg: dict[str, Any],
) -> tuple[str, float, float]:
    p5 = u["t5"] / float(max(bcfg.get("budget_5h", 1), 1))
    p7 = u["t7"] / float(max(bcfg.get("budget_7d", 1), 1))
    worst = max(p5, p7)
    thresholds = cfg.get("thresholds", {})
    red = thresholds.get("red", 0.85)
    yellow = thresholds.get("yellow", 0.6)
    if worst >= red:
        level = "RED"
    elif worst >= yellow:
        level = "YELLOW"
    else:
        level = "GREEN"
    return (level, p5, p7)
