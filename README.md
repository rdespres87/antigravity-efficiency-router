# ⚡ Antigravity Efficiency Router

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python: 3.9+](https://img.shields.io/badge/Python-3.9+-brightgreen.svg)]()
[![Platform: Antigravity](https://img.shields.io/badge/Platform-Google%20Antigravity-4285F4.svg)]()

> **Maximized intelligence per quota unit for Google Antigravity.**  
> Automatically protect your scarce Claude Opus/Sonnet quota by delegating mechanical tasks to Gemini Flash, keeping your premium reasoning capacity for the problems that actually need it.

---

[한국어 문서 (README.ko.md)](README.ko.md)

---

## 📌 The Problem

Google Antigravity provides access to top-tier reasoning models like **Claude Opus 5.5**, but non-Gemini models operate under strict, non-transparent rolling 5-hour and weekly quotas. 

Without intelligent routing:
* Simple mechanical tasks (searching files, reading logs, boilerplate formatting, codebase survey) drain the exact same expensive quota as complex architecture design.
* Developers hit rate limits unexpectedly in the middle of deep engineering sessions.
* Subagents inadvertently spawn under the premium model, burning quota exponentially.

## 💡 The Solution

**Antigravity Efficiency Router** is a zero-dependency, plug-and-play global plugin for Google Antigravity that:

1. **Zero-Token Task Classification with Context Memory**: Evaluates every user prompt with a keyword/length heuristic (no model call, 0 tokens) into 4 tiers. Short continuation replies (e.g. *"proceed"*, *"go ahead"*, *"fix it"*) automatically inherit the previous turn's depth (`T3(ctx)` / `T2(ctx)`). It is only a hint; the main model's own judgment always overrides it:
   - **T0 (Trivial)**: Chit-chat, quick questions.
   - **T1 (Mechanical)**: File search, log review, formatting, research.
   - **T2 (Standard)**: Feature implementation, regular bug fixes.
   - **T3 (Hard)**: Architecture, concurrency, subtle bugs, security.
2. **Cache-Aware Incremental Token Accounting**: Intercepts model calls (`PreInvocation`) and calculates only **new incremental tokens + prompt cache discount (10% weight)** instead of re-billing the entire conversation history every turn. Cross-platform advisory file locking (`msvcrt` / `fcntl`) ensures thread/process safety across concurrent subagents.
3. **Smart Delegation & Local Offloading**: Mechanical work (T1) goes to cheap `flash` subagents; standard work (T2) goes to `pro` when it doesn't need the main model's judgment (always when the premium budget is tight). When LM Studio is running, mechanical coding tasks and unit tests can be completely offloaded to local models (0 cloud tokens).
4. **Mandatory Merciless Local Audit**: Enforces an adversarial zero-cloud-token code audit via the local model after every code development or bug fix before git commit.
5. **Zero-Click Auto Routing (ceiling model)**: You pick the strongest model once as the main model; everything below it is routed automatically, per question:
   - **Auto mode** (main = Claude Opus or any newer top model): T3 is solved by Claude itself, T2 by Gemini Pro or Claude, T1 by Flash, T0 answered briefly.
   - **Economy mode** (main = Gemini Flash): T3 is handed to a Gemini Pro subagent automatically; Claude quota is never touched.
   - Why a ceiling? Antigravity subagents can only run Gemini tiers (`flash_lite`/`flash`/`pro`) or inherit the main model, so Claude can only be reached as the main model.
6. **Generative UI Dashboard & Accurate Calibration**: View your real-time usage and savings directly inside the chat interface (`"show usage"` or `"사용량 보여줘"`). Calibrate thresholds at any time using your actual provider percentage: `python scripts/router.py calibrate claude 5h <actual_percent>`.
7. **Multilingual Token Efficiency Protocol (Hybrid Optimization)**: Eliminates the 30%–50% BPE token surcharge of non-English languages (e.g. French) through a 4-layer strategy:
   - *Telegraphic Style*: Conversational turns use direct phrasing, action verbs, and concise bullets without polite filler.
   - *Quota-Adaptive Asymmetry*: Routine chat remains in French; complex technical deliverables (>20 lines) switch to dense technical English under `YELLOW` / `RED` quota.
   - *English-Only Persistent Memory*: All session files (`SESSION_STATE.md`, `HANDOFF.md`, `TASKS.md`), Headroom cache entries, and `/compact` summaries are kept strictly in English to maximize context density.
   - *Local Offloading*: Offload heavy mechanical coding, boilerplate, and the Phase 3 adversarial audit to the local model via `execute_local_task` (0 cloud tokens).

---

## 🚀 Quick Start (1-Minute Install)

Clone this repository into your global Antigravity plugins directory:

### macOS / Linux
```bash
git clone https://github.com/apeapexxx/antigravity-efficiency-router.git ~/.gemini/config/plugins/efficiency-router
```

### Windows (PowerShell)
```powershell
git clone https://github.com/apeapexxx/antigravity-efficiency-router.git "$HOME\.gemini\config\plugins\efficiency-router"
```

Restart Antigravity or open a new conversation. The plugin is **enabled automatically**.

**Then pick your ceiling model once** (model dropdown) — no per-question switching:

| Main model | Mode | Who answers hard (T3) questions |
|---|---|---|
| Claude Opus (or newest top model) | **Auto** | Claude itself; easier work is routed down to Pro / Flash |
| Gemini Flash | **Economy** | A Gemini Pro subagent; Claude quota is never used |

---

## 🖥️ In-Chat Usage

Once installed, the router works entirely in the background. You can interact with it naturally:

| What you say | What happens |
|---|---|
| `"사용량 보여줘"` or `"show usage"` | Renders an interactive Generative UI dashboard inline in your chat. |
| *"Hit a rate limit!"* | Run calibration so thresholds match your actual account caps. |
| Normal coding | The agent silently delegates mechanical subtasks to save your quota. |

---

## 📊 In-Chat Generative UI Dashboard

Ask the agent for usage status anytime to see:
* Real-time 5-hour rolling & 7-day quota gauge per model tier.
* Hourly usage trends (last 24 hours).
* 7-day Offload Ratio (% of tasks handled outside of expensive Claude quota).
* Automated status recommendations (`GREEN` / `YELLOW` / `RED`).

---

## 🛠️ CLI & Calibration

You can also inspect or tune budgets directly from your terminal:

```bash
# Check current status
python scripts/router.py status

# Calibrate budgets immediately after hitting a real provider limit
python scripts/router.py calibrate claude 5h

# Map a new or preview model name to a budget bucket
python scripts/router.py alias "gemini-4-argon" gemini_pro

# Clear local usage ledger
python scripts/router.py reset
```

---

## 🔮 Model Tiers (Gemini 4 + Local Dual LM Studio)

`router_config.json` maps Antigravity models into 4 quota-aware buckets alongside Dual Local LM Studio offloading:

| Bucket | Tier | Models / Patterns | Role |
| :--- | :--- | :--- | :--- |
| `gemini_flash` | `cheap` | `flash`, `lite`, `hydrogen` (**Gemini 4 Hydrogen**) | Fast responses, search, routine agentic coding (`T0`/`T1`) |
| `gemini_pro` | `strong` | `gemini.*pro`, `\bpro\b`, `neon` (**Gemini 4 Neon**) | Cost-controlled advanced reasoning, analysis & architecture (`T2`/`T3`) |
| `gemini_carbon` / `claude` | `premium` | `carbon` (**Gemini 4 Carbon**), `claude`, `opus`, `sonnet` | Major overhauls & heaviest reasoning (`T3+`) |

> Under **`RED`** quota, the cloud model switches to **pure orchestrator mode**: all code generation, unit tests, error diagnosis, and Phase 3 audits are offloaded to LM Studio via `execute_local_task` (0 cloud tokens).

You can also add custom frontier buckets directly in `router_config.json`:

```json
{
  "buckets": {
    "gemini_argon": {
      "tier": "premium",
      "patterns": ["argon", "gemini-4"],
      "budget_5h": 20000000,
      "budget_7d": 200000000
    }
  }
}
```

---

## 🛡️ Architecture & Safety

* **Fail-Safe**: If any hook fails or encounters malformed data, it prints `{}` and exits with code 0. **It will never crash or interrupt your Antigravity agent loop.**
* **Zero Dependencies**: Built strictly using the Python 3.9+ standard library (`json`, `re`, `time`, `os`, `sys`). No `pip install` required.
* **Privacy**: Usage data and conversation IDs are stored strictly on your local machine (`data/`) and excluded from Git via `.gitignore`.

---

## 📄 License

[MIT License](LICENSE) © 2026
