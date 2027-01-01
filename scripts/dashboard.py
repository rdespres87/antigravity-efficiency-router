"""HTML dashboard builder for antigravity-efficiency-router (lazy-loaded)."""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable

BUCKET_COLORS = {
    "claude": "#d97757",
    "gemini_pro": "#4285f4",
    "gemini_flash": "#34a853",
    "unknown": "#9aa0a6",
}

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


def build_dashboard_data(
    cfg: dict[str, Any],
    now: float,
    *,
    read_ledger: Callable[[float], list[dict[str, Any]]],
    fetch_quotas: Callable[[], Any],
    get_real_quota_window: Callable[[str, str], dict[str, Any] | None],
    window_usage: Callable[[list[dict[str, Any]], str, float], dict[str, int]],
    level_for: Callable[[dict[str, int], dict[str, Any], dict[str, Any]], tuple[str, float, float]],
) -> dict[str, Any]:
    entries = read_ledger(now)
    real = fetch_quotas()
    use_real = real is not None
    order = [k for k in cfg["buckets"] if k != "unknown"]
    if any(e.get("bucket") == "unknown" for e in entries):
        order.append("unknown")
    buckets: list[dict[str, Any]] = []
    worst = "GREEN"
    rank = {"GREEN": 0, "YELLOW": 1, "RED": 2}
    premium_level = "GREEN"
    for name in order:
        b = cfg["buckets"][name]
        u = window_usage(entries, name, now)
        info_5h = get_real_quota_window(name, "5h") if use_real else None
        info_7d = get_real_quota_window(name, "7d") if use_real else None

        if info_5h is not None or info_7d is not None:
            p5 = (
                (1.0 - info_5h["fraction"])
                if (info_5h and not info_5h.get("disabled"))
                else (1.0 if (info_5h and info_5h.get("disabled")) else None)
            )
            p7 = (
                (1.0 - info_7d["fraction"])
                if (info_7d and not info_7d.get("disabled"))
                else (1.0 if (info_7d and info_7d.get("disabled")) else None)
            )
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
                "real": True,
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
        buckets.append({
            "name": name,
            "t5": u["t5"], "b5": b.get("budget_5h", 0), "p5": round(p5, 4),
            "t7": u["t7"], "b7": b.get("budget_7d", 0), "p7": round(p7, 4),
            "disabled5": False, "disabled7": False,
            "level": lvl, "color": BUCKET_COLORS.get(name, "#9aa0a6"),
            "real": False,
        })
    hourly = []
    start = int(now // 3600) * 3600 - 23 * 3600
    for i in range(24):
        h0 = start + i * 3600
        row: dict[str, Any] = {"label": time.strftime("%m-%d %H:00", time.localtime(h0))}
        for e in entries:
            if h0 <= e.get("ts", 0) < h0 + 3600:
                bk = e.get("bucket", "unknown")
                row[bk] = row.get(bk, 0) + e.get("tok", 0)
        hourly.append(row)
    total7 = sum(x["t7"] for x in buckets)
    prem7 = sum(x["t7"] for x in buckets if cfg["buckets"][x["name"]].get("tier") == "premium")
    mix: dict[str, int] = {}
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
    return {
        "generated": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
        "level": worst,
        "buckets": buckets,
        "hourly": hourly,
        "order": order,
        "colors": BUCKET_COLORS,
        "offload": (1 - prem7 / float(total7)) if total7 else None,
        "calls": len(entries),
        "mix": mix,
        "rec": rec,
        "real": use_real,
    }


def render_dashboard(
    args: list[str],
    *,
    data_dir: str,
    cfg: dict[str, Any],
    data: dict[str, Any],
) -> str:
    out = args[0] if args else os.path.join(data_dir, "dashboard.html")
    html = DASHBOARD_HTML.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    return os.path.abspath(out)
