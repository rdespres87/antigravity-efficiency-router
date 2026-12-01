#!/usr/bin/env python3
"""Efficiency Router for Google Antigravity.

Two roles:
  1. `hook`  - PreInvocation hook. Logs every model call (model, estimated tokens)
               to a local ledger and injects a one-line budget status so the agent
               can route work to cheaper models when quota gets tight.
  2. CLI     - status / calibrate / set / alias / reset for the ledger and budgets.

Quota data comes from Antigravity's local language server API (real fractions),
NOT from token estimates. Token logging is still recorded for offload ratio stats.

Python 3.9 compatible, stdlib only. The hook must never crash the agent loop:
any failure prints `{}` and exits 0.
"""
import contextlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "router_config.json")
DATA_DIR = os.path.join(ROOT, "data")
LOG_PATH = os.path.join(DATA_DIR, "usage.jsonl")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
LAST_PAYLOAD_PATH = os.path.join(DATA_DIR, "last_payload.json")

H5 = 5 * 3600
D7 = 7 * 86400


LOCK_PATH = os.path.join(DATA_DIR, ".router.lock")


@contextlib.contextmanager
def file_lock(path=LOCK_PATH):
    """Cross-platform advisory file lock preventing concurrent write races."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a+")
    try:
        try:
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        except (ImportError, OSError):
            try:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass
        yield
    finally:
        try:
            try:
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except (ImportError, OSError):
                try:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except (ImportError, OSError):
                    pass
        except Exception:
            pass
        try:
            f.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- io
QUOTA_CACHE_PATH = os.path.join(DATA_DIR, "quota_cache.json")
_REAL_QUOTA_TTL = 30  # seconds


def _fetch_antigravity_quotas(force=False):
    """Fetch real quota fractions from Antigravity's local language server.

    Returns dict mapping plugin bucket names -> dict of windows:
      {
        "gemini_flash": {
          "5h": {"fraction": 0.76, "disabled": False, "description": "...", "reset": "..."},
          "7d": {"fraction": 0.11, "disabled": False, "description": "...", "reset": "..."}
        },
        ...
      }
    Falls back to cached file if within TTL.
    """
    now = time.time()
    if not force and os.path.exists(QUOTA_CACHE_PATH):
        try:
            with open(QUOTA_CACHE_PATH, encoding="utf-8") as f:
                cached = json.load(f)
                if now - cached.get("ts", 0) < _REAL_QUOTA_TTL:
                    return cached.get("data")
        except Exception:
            pass

    # Find agy process via ps
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True, text=True, check=True, timeout=3
        )
    except Exception:
        return None

    # Discover and pair (hub_port, csrf_token) directly from daemon discovery files or running agy instances
    candidates = []
    seen = set()

    # 1. Modern Antigravity: read daemon discovery files
    daemon_dirs = [
        Path.home() / ".gemini" / "antigravity" / "daemon",
        Path.home() / ".antigravity" / "daemon",
    ]
    for d in daemon_dirs:
        if d.is_dir():
            for hub_file in d.glob("hub_*.json"):
                try:
                    data = json.loads(hub_file.read_text())
                    pid = data.get("pid")
                    port = data.get("httpPort")
                    tok = data.get("csrfToken")
                    if pid and port and tok:
                        os.kill(pid, 0)
                        pair = (int(port), str(tok))
                        if pair not in seen:
                            seen.add(pair)
                            candidates.append(pair)
                except Exception:
                    continue

    # 2. Legacy fallback: parse CLI args from ps
    for line in result.stdout.strip().split("\n"):
        if "agy" not in line or "--csrf_token=" not in line or "--hub-port=" not in line:
            continue
        try:
            tok = line.split("--csrf_token=")[1].split()[0]
            port = int(line.split("--hub-port=")[1].split()[0])
            pair = (port, tok)
            if pair not in seen:
                seen.add(pair)
                candidates.append(pair)
        except (ValueError, IndexError):
            continue

    if not candidates:
        return None

    # Map Antigravity bucketId -> plugin buckets
    mapping = {
        "gemini-weekly": "gemini_flash",
        "gemini-5h": "gemini_flash",
        "gemini-argon-wtu-weekly": "gemini_pro",
        "3p-weekly": "claude",
        "3p-5h": "claude",
    }

    # Query language server on each candidate
    for port, token in candidates:
        url = f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
        headers = {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": token,
        }
        body = json.dumps({"project": " "}).encode()
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=2) as resp:
                data = json.loads(resp.read().decode())
                groups = data.get("response", {}).get("groups", [])
                if not groups:
                    continue

                res = {}
                for group in groups:
                    for bucket in group.get("buckets", []):
                        aggy_bid = bucket.get("bucketId", "")
                        plugin_bucket = mapping.get(aggy_bid)
                        if not plugin_bucket:
                            continue
                        frac = bucket.get("remainingFraction", 0.0)
                        desc = bucket.get("description", "")
                        window = bucket.get("window", "unknown")
                        disabled = bucket.get("disabled", False)
                        reset = bucket.get("resetTime", "")

                        win_key = "5h" if window == "5h" else "7d"
                        res.setdefault(plugin_bucket, {})[win_key] = {
                            "fraction": frac,
                            "disabled": disabled,
                            "description": desc,
                            "reset": reset,
                        }

                # Persist to disk cache
                save_json(QUOTA_CACHE_PATH, {"ts": now, "data": res})
                return res
        except Exception:
            continue

    return None


def get_real_quota_window(bucket, window="7d"):
    """Get real quota info for a bucket and window ('5h' or '7d').

    Returns dict:
      {
        "fraction": float,   # remaining fraction 0.0 - 1.0
        "disabled": bool,    # True if limit is disabled/exhausted
        "description": str,
        "reset": str
      }
    or None if no quota info exists for this bucket/window.
    """
    real = _fetch_antigravity_quotas()
    if not real:
        return None
    return real.get(bucket, {}).get(window)


def get_real_quota_fraction(bucket, window="7d"):
    """Get real remaining fraction (0.0-1.0) for a plugin bucket window.

    Returns float or None if unavailable/disabled.
    """
    info = get_real_quota_window(bucket, window)
    if not info or info.get("disabled", False):
        return None
    return info.get("fraction", None)


# --------------------------------------------------------------------------- io
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with file_lock():
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def load_config():
    cfg = load_json(CONFIG_PATH, None)
    if not cfg or "buckets" not in cfg:
        raise RuntimeError("router_config.json missing or invalid: " + CONFIG_PATH)
    return cfg


def read_ledger(now):
    entries = []
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if now - e.get("ts", 0) <= D7:
                    entries.append(e)
    except OSError:
        pass
    return entries


def append_ledger(entry):
    os.makedirs(DATA_DIR, exist_ok=True)
    with file_lock():
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def compact_ledger(entries):
    """Rewrite the ledger keeping only the last 7 days."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with file_lock():
        tmp = LOG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, LOG_PATH)


# ---------------------------------------------------------------------- logic
def classify(model, cfg):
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


def estimate_tokens(payload, cfg, state):
    """Estimate effective tokens accounting for prompt caching and incremental deltas.

    Instead of billing the entire transcript size every invocation (which causes
    linear/quadratic explosion in multi-turn chats), we bill:
      - First turn: base_overhead + total_tokens
      - Subsequent turns: marginal_overhead + delta_tokens + int(cached_tokens * cache_weight)
    """
    bpt = float(cfg.get("bytes_per_token", 4))
    base = int(cfg.get("base_overhead_tokens", 8000))
    marginal = int(cfg.get("marginal_overhead_tokens", 1000))
    cache_weight = float(cfg.get("cache_weight", 0.10))
    max_tokens = int(cfg.get("max_context_tokens", 1000000))

    tp = payload.get("transcriptPath") or ""
    candidates = []
    if tp:
        candidates.append(os.path.join(os.path.dirname(tp), "transcript_full.jsonl"))
        candidates.append(tp)
    curr_size = 0
    for c in candidates:
        try:
            curr_size = os.path.getsize(c)
            break
        except OSError:
            continue

    if curr_size <= 0:
        return base

    conv_id = payload.get("conversationId") or "default"
    conv_map = state.setdefault("conversations", {})
    conv_info = conv_map.get(conv_id, {})
    last_size = conv_info.get("last_size", 0)
    turns = conv_info.get("turns", 0)

    if turns == 0 or last_size <= 0:
        # First invocation in this conversation: base overhead + full size
        tokens = base + int(curr_size / bpt)
    else:
        # Subsequent invocation: new delta bytes + cached tokens discount
        delta_bytes = max(0, curr_size - last_size)
        delta_tokens = int(delta_bytes / bpt)
        cached_tokens = int(last_size / bpt)
        effective_cached = int(cached_tokens * cache_weight)
        tokens = marginal + delta_tokens + effective_cached

    # Update conversation offset tracking
    conv_map[conv_id] = {
        "last_size": curr_size,
        "turns": turns + 1,
        "updated": time.time(),
    }
    # Keep state tidy (prune conversations older than 7 days)
    if len(conv_map) > 200:
        now_ts = time.time()
        for k in list(conv_map.keys()):
            if now_ts - conv_map[k].get("updated", 0) > D7:
                del conv_map[k]

    return min(max(tokens, marginal), max_tokens)


_CONTINUATION = re.compile(
    r"^(?:응|어|네|예|ㅇㅇ|ㅇ|그래|그렇게|계속|진행|해봐|해줘|다음|코드|짜줘|풀어줘|수정|1번|2번|3번|"
    r"ok|okay|yes|yep|continue|proceed|go ahead|do it|fix it|run it|sure)",
    re.I)


def get_recent_requests(payload, tail_bytes=262144):
    """Return (current_request, previous_request) from transcript tail."""
    tp = payload.get("transcriptPath") or ""
    if not tp:
        return "", ""
    try:
        with open(tp, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            chunk = f.read().decode("utf-8", "replace")
    except OSError:
        return "", ""
    user_inputs = []
    for line in reversed(chunk.splitlines()):
        if '"USER_INPUT"' not in line:
            continue
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if step.get("type") != "USER_INPUT":
            continue
        text = step.get("content") or ""
        m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
        req = (m.group(1) if m else text).strip()
        if req:
            user_inputs.append(req)
        if len(user_inputs) >= 2:
            break
    curr = user_inputs[0] if user_inputs else ""
    prev = user_inputs[1] if len(user_inputs) > 1 else ""
    return curr, prev


_T3 = re.compile(
    r"아키텍처|설계|구조를? ?잡|architect|design|보안|security|취약|vulnerab|race cond|동시성|concurren|"
    r"deadlock|데드락|메모리 ?누수|memory leak|성능 ?최적화|optimi[sz]|마이그레이션|migrat|"
    r"원인 ?분석|root cause|trade-?off|어떤 방식이|best approach|scalab|확장성|고효율화|"
    r"전략|strategy|접근 ?방식|어떻게 하면|how should|모델 ?(?:배치|분배)",
    re.I)
_T2 = re.compile(
    r"구현|만들어|추가해|개발|implement|\badd\b|build|create|수정해|고쳐|\bfix|bug|버그|에러|error|"
    r"테스트 ?작성|feature|기능|refactor|리팩",
    re.I)
_T1 = re.compile(
    r"찾아|검색|search|find|grep|어디|where|요약|summar|번역|translat|변환|convert|정리해|목록|"
    r"\blist\b|읽어|rename|포맷|format|로그|\blogs?\b|조사|리서치|research|알아봐|비교해",
    re.I)


def raw_classify(text):
    if not text:
        return 0
    n = len(text)
    if _T3.search(text):
        s = 3
    elif _T2.search(text):
        s = 2
    elif _T1.search(text):
        s = 1
    else:
        s = 0 if n < 40 else 1
    if s in (1, 2) and (n > 1500 or text.count("```") >= 2):
        s += 1
    return s


def classify_task(curr_text, prev_text="", prev_tier=""):
    """Heuristic complexity tier with multi-turn context inheritance."""
    if not curr_text:
        return "T?"
    score = raw_classify(curr_text)
    # Context inheritance: Only inherit when the user prompt is a continuation of prior deep work
    if score <= 1 and len(curr_text) < 40 and _CONTINUATION.search(curr_text.strip()):
        prev_score = raw_classify(prev_text) if prev_text else 0
        if prev_score >= 2:
            return "T%d(ctx)" % prev_score
        if prev_tier and prev_tier.startswith(("T2", "T3")):
            return prev_tier + "(ctx)"
    return "T%d" % score


def window_usage(entries, bucket, now):
    u = {"t5": 0, "t7": 0, "n5": 0, "n7": 0}
    for e in entries:
        if e.get("bucket") != bucket:
            continue
        age = now - e.get("ts", 0)
        if age <= D7:
            u["t7"] += e.get("tok", 0)
            u["n7"] += 1
        if age <= H5:
            u["t5"] += e.get("tok", 0)
            u["n5"] += 1
    return u


def level_for(u, bcfg, cfg):
    p5 = u["t5"] / float(max(bcfg.get("budget_5h", 1), 1))
    p7 = u["t7"] / float(max(bcfg.get("budget_7d", 1), 1))
    th = cfg.get("thresholds", {})
    worst = max(p5, p7)
    if worst >= th.get("red", 0.85):
        lvl = "RED"
    elif worst >= th.get("yellow", 0.6):
        lvl = "YELLOW"
    else:
        lvl = "GREEN"
    return lvl, p5, p7


LMSTUDIO_LOCK_PATH = os.environ.get(
    "LMSTUDIO_LOCK_PATH",
    os.path.expanduser("~/.gemini/tmp/lmstudio_queue.lock"),
)
_LOCAL_LM_HTTP_TIMEOUT_SEC = 1.0


def _is_local_lm_busy(lock_path=None):
    """Return True if another process currently holds the shared LM Studio queue lock."""
    effective_path = lock_path or LMSTUDIO_LOCK_PATH
    if not os.path.exists(effective_path):
        return False
    try:
        f = open(effective_path, "a+")
    except OSError:
        return False
    try:
        try:
            import msvcrt
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                return False
            except OSError:
                return True
        except ImportError:
            try:
                import fcntl
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                    return False
                except (BlockingIOError, OSError):
                    return True
            except ImportError:
                return False
    finally:
        try:
            f.close()
        except OSError:
            pass


def _check_local_lm_status(host: str = "http://127.0.0.1:1234") -> str:
    """Quick check if LM Studio is running and has loaded LLM models."""
    busy = _is_local_lm_busy()
    models = []
    try:
        req = urllib.request.Request(f"{host}/api/v0/models")
        with urllib.request.urlopen(req, timeout=_LOCAL_LM_HTTP_TIMEOUT_SEC) as resp:
            if resp.status != 200:
                raise urllib.error.URLError(f"HTTP {resp.status}")
            data = json.loads(resp.read().decode("utf-8"))
        models = [
            m.get("id", "")
            for m in data.get("data", [])
            if m.get("id")
            and m.get("state") == "loaded"
            and m.get("type") != "embeddings"
            and "embed" not in m.get("id", "").lower()
        ]
    except (urllib.error.URLError, json.JSONDecodeError, OSError, ValueError, TypeError):
        try:
            req = urllib.request.Request(f"{host}/v1/models")
            with urllib.request.urlopen(req, timeout=_LOCAL_LM_HTTP_TIMEOUT_SEC) as resp:
                if resp.status != 200:
                    return " | local=busy(queued)" if busy else " | ⚠️ local=OFFLINE"
                data = json.loads(resp.read().decode("utf-8"))
            models = [
                m.get("id", "")
                for m in data.get("data", [])
                if m.get("id") and "embed" not in m.get("id", "").lower()
            ]
        except (urllib.error.URLError, json.JSONDecodeError, OSError, ValueError, TypeError):
            return " | local=busy(queued)" if busy else " | ⚠️ local=OFFLINE"

    busy_suffix = "[busy]" if busy else ""
    if len(models) >= 2:
        has_splash = any("splash" in m.lower() for m in models)
        has_35b = any("35b" in m.lower() or "a3b" in m.lower() for m in models)
        if has_splash and has_35b:
            return f" | local=dual(splash+35b){busy_suffix}"
        return f" | local=dual({len(models)}m){busy_suffix}"
    if models:
        model_name = models[0].split("/")[-1]
        return f" | local={model_name[:14]}{busy_suffix}"
    return " | local=busy(queued)" if busy else " | ⚠️ local=NO_MODEL"


def _read_local_telemetry_badge(stats_path: Optional[str] = None) -> str:
    """Return compact cumulative local telemetry summary for the model badge."""
    path = stats_path or os.environ.get(
        "TIERED_ROUTER_STATS_PATH",
        os.path.expanduser("~/.gemini/tmp/tiered_router_stats.jsonl"),
    )
    calls = 0
    tokens = 0
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(rec, dict):
                    continue
                calls += 1
                if rec.get("success"):
                    try:
                        tokens += max(0, int(rec.get("tokens_used") or 0))
                    except (TypeError, ValueError):
                        pass
    except OSError:
        return ""
    if calls == 0:
        return ""
    tok_str = f"{tokens / 1000:.1f}k" if tokens >= 1000 else str(tokens)
    return f"{calls} local, {tok_str} tok"


def _build_local_directive(loc_str: str, lvl: str, hint: str) -> str:
    """Return an active PreInvocation Maker directive when Splash is loaded or queued."""
    low_loc = (loc_str or "").lower()
    if "splash" not in low_loc and "busy" not in low_loc:
        return ""
    if lvl == "RED":
        return (
            ' | [LOCAL-FIRST MAKER] Quota RED: MUST offload code/tests/docs/commits (>10L) '
            'to execute_local_task(role="maker") [Splash, 0 tok, FIFO queue]; '
            'Phase 3 audit -> role="inquisitor" [35B] | NO silent cloud fallback'
        )
    if lvl == "YELLOW" or (hint or "").startswith(("T1", "T2", "T3")):
        return (
            ' | [LOCAL-FIRST MAKER] Offload code/tests/docs/commits (>10L) '
            'to execute_local_task(role="maker") [Splash, 0 tok, FIFO queue]; '
            'Phase 3 audit -> role="inquisitor" [35B] | NO silent cloud fallback'
        )
    return ""


def _check_headroom_status():
    """Checks Headroom proxy status and recent auto-compressed files."""
    status_part = ""
    try:
        req = urllib.request.Request("http://127.0.0.1:8787/readyz")
        with urllib.request.urlopen(req, timeout=0.25) as resp:
            if resp.status == 200:
                status_part = "headroom=on"
    except Exception:
        status_part = "headroom=off"

    state_file = os.path.join(DATA_DIR, "headroom_auto_compressed.json")
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            age = time.time() - data.get("timestamp", 0)
            if age < 30:
                fn = data.get("file", "file")
                lines = data.get("lines", 0)
                h = data.get("hash", "")[:8]
                return f" | {status_part} (compressed {fn} {lines}L #{h})"
        except Exception:
            pass

    return f" | {status_part}" if status_part else ""


# ----------------------------------------------------------------------- hook
def run_hook():
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    payload = json.loads(raw) if raw.strip() else {}
    cfg = load_config()
    if not cfg.get("enabled", True):
        print("{}")
        return

    now = time.time()
    model = payload.get("modelName") or ""
    bucket = classify(model, cfg)
    bcfg = cfg["buckets"].get(bucket, cfg["buckets"].get("unknown", {}))
    tier = bcfg.get("tier", "premium")

    state = load_json(STATE_PATH, {})
    tok = estimate_tokens(payload, cfg, state)

    # Debug aid: keep the latest payload shape (small fields only).
    save_json(LAST_PAYLOAD_PATH, {k: v for k, v in payload.items() if not isinstance(v, (dict, list)) or k == "workspacePaths"})

    curr_req, prev_req = get_recent_requests(payload)
    hint = classify_task(curr_req, prev_req)

    entry = {
        "ts": round(now, 1),
        "conv": payload.get("conversationId", ""),
        "model": model,
        "bucket": bucket,
        "tok": tok,
        "hint": hint,
    }
    append_ledger(entry)

    entries = read_ledger(now)
    # Occasional compaction keeps the ledger small (~once per 500 calls).
    if state.get("since_compact", 0) >= 500:
        compact_ledger(entries)
        state["since_compact"] = 0
    else:
        state["since_compact"] = state.get("since_compact", 0) + 1
    save_json(STATE_PATH, state)

    u = window_usage(entries, bucket, now)
    lvl, p5, p7 = level_for(u, bcfg, cfg)

    # Override with real quota fractions from Antigravity API
    info_5h = get_real_quota_window(bucket, "5h")
    info_7d = get_real_quota_window(bucket, "7d")
    use_real = info_5h is not None or info_7d is not None

    if use_real:
        p5_real = (1.0 - info_5h["fraction"]) if (info_5h and not info_5h.get("disabled")) else (1.0 if (info_5h and info_5h.get("disabled")) else None)
        p7_real = (1.0 - info_7d["fraction"]) if (info_7d and not info_7d.get("disabled")) else (1.0 if (info_7d and info_7d.get("disabled")) else None)
        valid_p = [p for p in (p5_real, p7_real) if p is not None]
        worst = max(valid_p) if valid_p else 0.0
        th = cfg.get("thresholds", {})
        if worst >= th.get("red", 0.85):
            lvl = "RED"
        elif worst >= th.get("yellow", 0.6):
            lvl = "YELLOW"
        else:
            lvl = "GREEN"
        p5 = p5_real
        p7 = p7_real
        real_source = "REAL"
    else:
        real_source = "EST"

    dispatch = ""
    if tier == "cheap" and hint.startswith("T3"):
        dispatch = " | AUTO-PRO"
    elif tier == "premium" and hint.startswith(("T0", "T1")):
        dispatch = " | LIGHT"

    p5_str = "{:.0%}".format(p5) if p5 is not None else "N/A"
    p7_str = "{:.0%}".format(p7) if p7 is not None else "N/A"
    loc_str = _check_local_lm_status()
    local_dir = _build_local_directive(loc_str, lvl, hint)
    head_str = _check_headroom_status()
    active_model = model or bucket
    loc_badge = loc_str.replace(" | local=", "").strip() or "off"
    telem_badge = _read_local_telemetry_badge()
    telem_suffix = f" · {telem_badge}" if telem_badge else ""
    badge_dir = (
        f" | [MODEL BADGE] End every final reply with: "
        f"> **Modèle**: `{active_model}` ({lvl} · task~{hint}) | **Local**: `{loc_badge}`{telem_suffix} "
        f"(also note Maker/Inquisitor if used this turn)"
    )
    msg = "[router] main={b}/{t} | 5h {p5} . 7d {p7} ({src}) | {lvl} | task~{h}{d}{loc}{ldir}{head}{badge} | [PHASE TRANSITIONS] Output phase banner (### [PHASE X/5 : ...]) ONCE per phase transition (do not repeat on every tool call)!".format(
        b=bucket, t=tier, p5=p5_str, p7=p7_str, lvl=lvl, h=hint, d=dispatch, src=real_source, loc=loc_str, ldir=local_dir, head=head_str, badge=badge_dir
    )

    # Only inject visible system message on the initial invocation of a user turn (invocationNum <= 1)
    # or if quota hits RED (emergency notice).
    # All intermediate tool invocations within the same turn will be 100% silent and clean!
    inv_num = payload.get("invocationNum", 1)
    is_emergency = (lvl == "RED")

    if inv_num > 1 and not is_emergency:
        print("{}")
        return

    out = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg
                }
            }
        ]
    }
    print(json.dumps(out, ensure_ascii=False))


# ------------------------------------------------------------------------ cli
def fmt_tok(n):
    if n >= 1000000:
        return "{:.1f}M".format(n / 1e6)
    if n >= 1000:
        return "{:.0f}k".format(n / 1e3)
    return str(int(n))


def cmd_status():
    cfg = load_config()
    now = time.time()
    entries = read_ledger(now)
    real = _fetch_antigravity_quotas()
    source = "REAL" if real else "estimates"
    print("Efficiency Router  ({} quota data)".format(source))
    print("{:<13} {:<8} {:>16} {:>6} {:>17} {:>6} {:>7}".format(
        "bucket", "tier", "5h used/budget", "5h%", "7d used/budget", "7d%", "level"))
    total7 = 0
    by_bucket7 = {}
    for name, b in cfg["buckets"].items():
        u = window_usage(entries, name, now)
        by_bucket7[name] = u["t7"]
        total7 += u["t7"]
        if u["n7"] == 0 and name == "unknown":
            continue

        info_5h = get_real_quota_window(name, "5h") if real else None
        info_7d = get_real_quota_window(name, "7d") if real else None

        if info_5h is not None or info_7d is not None:
            # 5h window
            if info_5h is None:
                txt_5h, pct_5h = "N/A", "-"
                p5 = None
            elif info_5h.get("disabled"):
                txt_5h, pct_5h = "DISABLED", "100%"
                p5 = 1.0
            else:
                p5 = 1.0 - info_5h.get("fraction", 0.0)
                txt_5h, pct_5h = "REAL", "{:.0%}".format(p5)

            # 7d window
            if info_7d is None:
                txt_7d, pct_7d = "N/A", "-"
                p7 = None
            elif info_7d.get("disabled"):
                txt_7d, pct_7d = "DISABLED", "100%"
                p7 = 1.0
            else:
                p7 = 1.0 - info_7d.get("fraction", 0.0)
                txt_7d, pct_7d = "REAL", "{:.0%}".format(p7)

            valid_p = [p for p in (p5, p7) if p is not None]
            worst = max(valid_p) if valid_p else 0.0
            th = cfg.get("thresholds", {})
            if worst >= th.get("red", 0.85):
                lvl = "RED"
            elif worst >= th.get("yellow", 0.6):
                lvl = "YELLOW"
            else:
                lvl = "GREEN"

            print("{:<13} {:<8} {:>16} {:>6} {:>17} {:>6} {:>7}".format(
                name, b.get("tier", "?"),
                txt_5h, pct_5h,
                txt_7d, pct_7d,
                lvl))
        else:
            lvl, p5, p7 = level_for(u, b, cfg)
            print("{:<13} {:<8} {:>16} {:>6} {:>17} {:>6} {:>7}".format(
                name, b.get("tier", "?"),
                "{}/{}".format(fmt_tok(u["t5"]), fmt_tok(b.get("budget_5h", 0))), "{:.0%}".format(p5),
                "{}/{}".format(fmt_tok(u["t7"]), fmt_tok(b.get("budget_7d", 0))), "{:.0%}".format(p7),
                lvl))
    if total7:
        prem = sum(v for k, v in by_bucket7.items() if cfg["buckets"].get(k, {}).get("tier") == "premium")
        print("\nOffload ratio (7d, non-premium share of tokens): {:.0%}".format(1 - prem / float(total7)))
    unknown = sorted({e.get("model", "") for e in entries if e.get("bucket") == "unknown"})
    if unknown:
        print("Unmapped model names (map with `alias`): " + ", ".join(repr(m) for m in unknown))
    convs = len({e.get("conv") for e in entries})
    print("Calls logged (7d): {}  across {} conversations".format(len(entries), convs))


BUCKET_COLORS = {"claude": "#d97757", "gemini_pro": "#4285f4", "gemini_flash": "#34a853", "unknown": "#9aa0a6"}

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-3">
<div class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 shadow-sm space-y-3">
  <div class="flex items-center justify-between">
    <div>
      <div class="font-semibold">Efficiency Router</div>
      <div class="text-xs text-[var(--muted-foreground)]" id="gen"></div>
    </div>
    <span id="lvl" class="text-xs font-semibold px-2 py-1 rounded-full"></span>
  </div>
  <div id="buckets" class="space-y-2"></div>
  <div>
    <div class="text-xs text-[var(--muted-foreground)] mb-1">Last 24h (estimated hourly tokens)</div>
    <div id="chart" class="flex items-end gap-[2px] h-16"></div>
    <div id="legend" class="flex gap-3 mt-1 text-xs text-[var(--muted-foreground)]"></div>
  </div>
  <div class="grid grid-cols-3 gap-2 text-center">
    <div class="rounded-lg border border-[var(--border)] p-2"><div class="text-lg font-semibold" id="off"></div><div class="text-xs text-[var(--muted-foreground)]">Offload Ratio (7d, non-premium)</div></div>
    <div class="rounded-lg border border-[var(--border)] p-2"><div class="text-lg font-semibold" id="calls"></div><div class="text-xs text-[var(--muted-foreground)]">Calls (7d)</div></div>
    <div class="rounded-lg border border-[var(--border)] p-2"><div id="mix" class="flex h-3 rounded overflow-hidden mt-1"></div><div class="text-xs text-[var(--muted-foreground)] mt-2" id="mixl"></div></div>
  </div>
  <div id="rec" class="text-sm rounded-lg p-2 border border-[var(--border)]"></div>
</div>
<script>
const D = __DATA__;
const LV = {GREEN:["#34a853","OK"],YELLOW:["#f9ab00","Conserving"],RED:["#ea4335","Near Limit"]};
const fmt = n => n>=1e6?(n/1e6).toFixed(1)+"M":n>=1e3?Math.round(n/1e3)+"k":String(n);
const pct = p => Math.round(p*100)+"%";
document.getElementById("gen").textContent = D.generated + (D.real ? " · Quotas réels (API)" : " · Estimations");
const lv = LV[D.level]; const b = document.getElementById("lvl");
b.textContent = D.level+" · "+lv[1]; b.style.background = lv[0]+"26"; b.style.color = lv[0];
const bar = (p,c) => `<div class="h-1.5 rounded bg-[var(--border)] overflow-hidden"><div class="h-full rounded" style="width:${Math.min(100,p*100)}%;background:${c}"></div></div>`;
document.getElementById("buckets").innerHTML = D.buckets.map(x => {
  if (x.real) {
    const rem5 = x.p5 !== null ? Math.round((1 - x.p5) * 100) : null;
    const rem7 = x.p7 !== null ? Math.round((1 - x.p7) * 100) : null;
    const txt5 = x.disabled5 ? "DISABLED" : (rem5 !== null ? rem5 + "%" : "N/A");
    const txt7 = x.disabled7 ? "DISABLED" : (rem7 !== null ? rem7 + "%" : "N/A");
    const val5 = x.p5 !== null ? x.p5 : 0;
    const val7 = x.p7 !== null ? x.p7 : 0;
    return `<div class="grid grid-cols-[100px_1fr_1fr] gap-3 items-center text-xs">
      <div><span class="inline-block w-2 h-2 rounded-full mr-1" style="background:${x.color}"></span>${x.name}</div>
      <div><div class="flex justify-between text-[var(--muted-foreground)] mb-0.5"><span>5h remaining</span><span class="${x.disabled5 ? 'text-red-500 font-semibold' : ''}">${txt5}</span></div>${bar(val5,x.color)}</div>
      <div><div class="flex justify-between text-[var(--muted-foreground)] mb-0.5"><span>7d remaining</span><span class="${x.disabled7 ? 'text-red-500 font-semibold' : ''}">${txt7}</span></div>${bar(val7,x.color)}</div>
    </div>`;
  }
  return `<div class="grid grid-cols-[100px_1fr_1fr] gap-3 items-center text-xs">
    <div><span class="inline-block w-2 h-2 rounded-full mr-1" style="background:${x.color}"></span>${x.name}</div>
    <div><div class="flex justify-between text-[var(--muted-foreground)] mb-0.5"><span>5h ${fmt(x.t5)}/${fmt(x.b5)}</span><span>${pct(x.p5)} used (remaining ${pct(Math.max(0, 1 - x.p5))})</span></div>${bar(x.p5,x.color)}</div>
    <div><div class="flex justify-between text-[var(--muted-foreground)] mb-0.5"><span>7d ${fmt(x.t7)}/${fmt(x.b7)}</span><span>${pct(x.p7)} used</span></div>${bar(x.p7,x.color)}</div>
  </div>`;
}).join("");
const mx = Math.max(1, ...D.hourly.map(h => D.order.reduce((s,k)=>s+(h[k]||0),0)));
document.getElementById("chart").innerHTML = D.hourly.map(h => {
  const segs = D.order.filter(k=>h[k]).map(k=>`<div style="height:${h[k]/mx*64}px;background:${D.colors[k]}"></div>`).join("");
  return `<div class="flex-1 flex flex-col-reverse rounded-sm overflow-hidden bg-[var(--border)]/30" title="${h.label}">${segs}</div>`;
}).join("");
document.getElementById("legend").innerHTML = D.order.map(k=>`<span><span class="inline-block w-2 h-2 rounded-full mr-1" style="background:${D.colors[k]}"></span>${k}</span>`).join("");
document.getElementById("off").textContent = D.offload===null?"-":pct(D.offload);
document.getElementById("calls").textContent = D.calls;
const MC = {T0:"#9aa0a6",T1:"#34a853",T2:"#4285f4",T3:"#d97757"};
const tot = Object.values(D.mix).reduce((a,c)=>a+c,0)||1;
document.getElementById("mix").innerHTML = ["T0","T1","T2","T3"].map(t=>`<div style="width:${(D.mix[t]||0)/tot*100}%;background:${MC[t]}"></div>`).join("");
document.getElementById("mixl").textContent = "Task difficulty " + ["T0","T1","T2","T3"].map(t=>t+":"+((D.mix[t]||0))).join(" ");
document.getElementById("rec").textContent = D.rec;
</script>
</body></html>
"""


def build_dashboard_data(cfg, now):
    entries = read_ledger(now)
    real = _fetch_antigravity_quotas()
    use_real = real is not None
    order = [k for k in cfg["buckets"] if k != "unknown"]
    if any(e.get("bucket") == "unknown" for e in entries):
        order.append("unknown")
    buckets, worst = [], "GREEN"
    rank = {"GREEN": 0, "YELLOW": 1, "RED": 2}
    premium_level = "GREEN"
    for name in order:
        b = cfg["buckets"][name]
        u = window_usage(entries, name, now)
        info_5h = get_real_quota_window(name, "5h") if use_real else None
        info_7d = get_real_quota_window(name, "7d") if use_real else None

        # Use real quota if available
        if info_5h is not None or info_7d is not None:
            p5 = (1.0 - info_5h["fraction"]) if (info_5h and not info_5h.get("disabled")) else (1.0 if (info_5h and info_5h.get("disabled")) else None)
            p7 = (1.0 - info_7d["fraction"]) if (info_7d and not info_7d.get("disabled")) else (1.0 if (info_7d and info_7d.get("disabled")) else None)
            valid_p = [p for p in (p5, p7) if p is not None]
            worst_lvl = max(valid_p) if valid_p else 0.0
            th = cfg.get("thresholds", {})
            if worst_lvl >= th.get("red", 0.85):
                lvl = "RED"
            elif worst_lvl >= th.get("yellow", 0.6):
                lvl = "YELLOW"
            else:
                lvl = "GREEN"

            buckets.append({
                "name": name,
                "t5": u["t5"], "b5": b.get("budget_5h", 0), "p5": round(p5, 4) if p5 is not None else None,
                "t7": u["t7"], "b7": b.get("budget_7d", 0), "p7": round(p7, 4) if p7 is not None else None,
                "disabled5": bool(info_5h and info_5h.get("disabled")),
                "disabled7": bool(info_7d and info_7d.get("disabled")),
                "level": lvl,
                "color": BUCKET_COLORS.get(name, "#9aa0a6"),
                "real": True
            })
            if rank[lvl] > rank[worst]:
                worst = lvl
            if b.get("tier") == "premium" and rank[lvl] > rank[premium_level]:
                premium_level = lvl
            continue

        lvl, p5, p7 = level_for(u, b, cfg)
        if rank[lvl] > rank[worst]:
            worst = lvl
        if b.get("tier") == "premium" and rank[lvl] > rank[premium_level]:
            premium_level = lvl
        buckets.append({"name": name, "t5": u["t5"], "b5": b.get("budget_5h", 0), "p5": round(p5, 4),
                        "t7": u["t7"], "b7": b.get("budget_7d", 0), "p7": round(p7, 4),
                        "disabled5": False, "disabled7": False,
                        "level": lvl, "color": BUCKET_COLORS.get(name, "#9aa0a6"),
                        "real": False})
    hourly = []
    start = int(now // 3600) * 3600 - 23 * 3600
    for i in range(24):
        h0 = start + i * 3600
        row = {"label": time.strftime("%m-%d %H:00", time.localtime(h0))}
        for e in entries:
            if h0 <= e.get("ts", 0) < h0 + 3600:
                row[e.get("bucket", "unknown")] = row.get(e.get("bucket", "unknown"), 0) + e.get("tok", 0)
        hourly.append(row)
    total7 = sum(x["t7"] for x in buckets)
    prem7 = sum(x["t7"] for x in buckets if cfg["buckets"][x["name"]].get("tier") == "premium")
    mix = {}
    for e in entries:
        h = e.get("hint")
        if h in ("T0", "T1", "T2", "T3"):
            mix[h] = mix.get(h, 0) + 1
    if premium_level == "RED":
        rec = "🔴 Limite Claude atteinte ou imminente — privilégier Gemini Flash pour les tâches courantes."
    elif premium_level == "YELLOW":
        rec = "🟡 Mode conservation — tâches simples/standard déléguées automatiquement à Flash/Pro."
    else:
        rec = "🟢 Quotas nominaux — usage normal."
    return {"generated": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)), "level": worst,
            "buckets": buckets, "hourly": hourly, "order": order, "colors": BUCKET_COLORS,
            "offload": (1 - prem7 / float(total7)) if total7 else None,
            "calls": len(entries), "mix": mix, "rec": rec, "real": use_real}


def cmd_dashboard(args):
    cfg = load_config()
    out = args[0] if args else os.path.join(DATA_DIR, "dashboard.html")
    data = build_dashboard_data(cfg, time.time())
    html = DASHBOARD_HTML.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(os.path.abspath(out))


def cmd_calibrate(args):
    """Call right after you hit a real limit or check UI quota: sets budget based on real %."""
    cfg = load_config()
    if not args:
        sys.exit("usage: calibrate <bucket> [5h|7d] [actual_pct] [--remaining|-r]")
    bucket = args[0]

    # Parse flags like --remaining or -r
    is_remaining = False
    clean_args = []
    for a in args[1:]:
        if a in ("--rem", "--remaining", "-r"):
            is_remaining = True
        else:
            clean_args.append(a)

    window = clean_args[0] if clean_args else "5h"
    actual_pct = float(clean_args[1]) if len(clean_args) > 1 else 100.0

    if is_remaining:
        actual_pct = 100.0 - actual_pct

    if not 0 < actual_pct <= 100:
        sys.exit("actual percent must be in (0, 100]")
    if bucket not in cfg["buckets"]:
        sys.exit("unknown bucket: " + bucket)
    u = window_usage(read_ledger(time.time()), bucket, time.time())
    used = u["t5"] if window == "5h" else u["t7"]
    if used <= 0:
        sys.exit("no usage logged for {} in {} window; nothing to calibrate".format(bucket, window))
    new_budget = int(used / (actual_pct / 100.0))
    key = "budget_" + window
    old = cfg["buckets"][bucket].get(key)
    cfg["buckets"][bucket][key] = new_budget
    # Keep the other window proportionate if it was never calibrated.
    if window == "5h" and not cfg["buckets"][bucket].get("calibrated_7d"):
        cfg["buckets"][bucket]["budget_7d"] = new_budget * 10
    cfg["buckets"][bucket]["calibrated_" + window] = time.strftime("%Y-%m-%d %H:%M")
    save_json(CONFIG_PATH, cfg)
    print("{} {}: {} -> {} (logged {} = {:.0f}% used{})".format(
        bucket, key, fmt_tok(old or 0), fmt_tok(new_budget), fmt_tok(used), actual_pct,
        " [from {:.0f}% remaining]".format(100.0 - actual_pct) if is_remaining else ""))


def cmd_set(args):
    if len(args) != 3 or args[1] not in ("5h", "7d"):
        sys.exit("usage: set <bucket> <5h|7d> <tokens>")
    cfg = load_config()
    if args[0] not in cfg["buckets"]:
        sys.exit("unknown bucket: " + args[0])
    cfg["buckets"][args[0]]["budget_" + args[1]] = int(float(args[2]))
    save_json(CONFIG_PATH, cfg)
    print("ok")


def cmd_alias(args):
    if len(args) != 2:
        sys.exit("usage: alias <raw-model-name> <bucket>")
    cfg = load_config()
    if args[1] not in cfg["buckets"]:
        sys.exit("unknown bucket: " + args[1])
    cfg.setdefault("aliases", {})[args[0]] = args[1]
    save_json(CONFIG_PATH, cfg)
    # Re-bucket existing ledger entries for that model.
    entries = read_ledger(time.time())
    for e in entries:
        if e.get("model") == args[0]:
            e["bucket"] = args[1]
    compact_ledger(entries)
    print("ok")


def cmd_reset():
    for p in (LOG_PATH, STATE_PATH):
        if os.path.exists(p):
            os.remove(p)
    print("ledger cleared")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    argv = sys.argv[1:]
    cmd = argv[0] if argv else "status"
    if cmd == "hook":
        try:
            run_hook()
        except Exception as exc:  # never break the agent loop
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(os.path.join(DATA_DIR, "hook_errors.log"), "a", encoding="utf-8") as f:
                    f.write("{} {!r}\n".format(time.strftime("%Y-%m-%d %H:%M:%S"), exc))
            except Exception:
                pass
            print("{}")
        return
    if cmd == "status":
        cmd_status()
    elif cmd == "dashboard":
        cmd_dashboard(argv[1:])
    elif cmd == "calibrate":
        cmd_calibrate(argv[1:])
    elif cmd == "set":
        cmd_set(argv[1:])
    elif cmd == "alias":
        cmd_alias(argv[1:])
    elif cmd == "reset":
        cmd_reset()
    else:
        sys.exit("commands: status | calibrate <bucket> [5h|7d] | set <bucket> <5h|7d> <tokens> | alias <model> <bucket> | reset")


if __name__ == "__main__":
    main()
