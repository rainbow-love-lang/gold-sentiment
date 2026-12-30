import csv
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

CSV_PATH = "positionbook.csv"
OUT_DIR = "docs"
MAX_POINTS = 336          # 「現行」モードで表示する点数の上限（畳み込み後）
JST = timezone(timedelta(hours=9))
NET_MIN_SPAN = 6.0        # Net軸の最低表示幅（%）
NET_PAD_RATIO = 0.15      # データ範囲に対する上下の余白比
COLLAPSE_MIN = 3          # 同値がこの行数以上続いたら畳む／市場停止と見なす
LOOKBACK_HOURS = 3        # 何時間前と比較するか（旧仕様は「3点前」）
LOOKBACK_TOL_MIN = 60     # 目標時刻より古い側に許容するズレ（分）＝1バケット
VOL_THR = 0.02            # 建玉量が±2%動いたら「増減あり」
PRICE_THR = 0.0015        # 価格が±0.15%動いたら「上下あり」（3本とも共通）
AVG_THR = 0.0003          # 平均建値が±0.03%動いたら「動きあり」
NEAR_DIST = 30.0          # 建値帯への接近と見なす距離（ドル）
MIN_N_FOR_RATE = 20       # 母数がこれ未満のときは％を出さない

# 検証ホライズン。採取が毎時なので 1行＝1時間
HORIZONS = ((1, "1時間"), (4, "4時間"), (24, "1日"))

# 無変化の判定に使う列。価格は含めない
STILL_KEYS = ("net_vol_pct", "avg_long_price", "avg_short_price")

HEAD = """<!doctype html><html lang="ja"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>リテール建玉センチメント</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
body{background:#111;color:#eee;font-family:system-ui,sans-serif;margin:0;padding:12px}
h2{font-size:17px;margin:18px 0 2px}
h3{font-size:14px;margin:16px 0 6px;color:#ddd;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.meta{font-size:12px;color:#999;margin-bottom:10px;line-height:1.6}
.val{font-size:13px;color:#ccc;margin:0 0 8px;line-height:1.7}
.card{background:#1a1a1a;border-left:3px solid #4ea1ff;padding:10px 12px;
margin:8px 0 10px;border-radius:4px}
.label{font-size:16px;font-weight:bold;color:#fff}
.tags{font-size:12px;color:#ffb74d;margin-top:4px;line-height:1.6}
.note{font-size:12px;color:#999;margin-top:6px;line-height:1.6}
.diag{font-size:11px;color:#6d6d6d;margin-top:8px;padding-top:7px;
border-top:1px solid #2a2a2a;line-height:1.6}
.controls{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;
gap:8px;margin:10px 0 6px}
.btn-group{display:flex;flex-wrap:wrap;gap:4px;align-items:center}
.grp-label{font-size:11px;color:#888;margin-right:2px}
.btn{background:#1e1e1e;color:#bbb;border:1px solid #333;border-radius:4px;
padding:4px 9px;font-size:12px;cursor:pointer;line-height:1.4}
.btn:hover{border-color:#555;color:#fff}
.btn.active{background:#1b3a5c;color:#7cc0ff;border-color:#4ea1ff;font-weight:bold}
.range-info{font-size:11px;color:#999;margin:0 0 6px;line-height:1.5}
.range-info b{color:#ddd;font-weight:600}
.wrap{position:relative;height:52vh;min-height:280px;margin-bottom:8px}
.wrap-all{position:relative;height:36vh;min-height:220px;margin-bottom:26px}
.sep{border-top:1px solid #252525;margin:14px 0 6px}
b{color:#fff}
</style></head><body><div class="meta">Net＝(ロング数量−ショート数量)÷合計×100。プラスは買い持ち優勢。<br>
破線はリテールの平均建値（＝ストップが溜まりやすい帯）。価格はスポット基準。時刻はJST。<br>
建玉が動かない時間帯（週末など）は圧縮表示。ラベルの「〜」は時間が飛んでいる箇所。<br>
判定は「リテールと価格は逆相関する」という仮説に基づく検証用の表示です。<br>
ボタンで表示期間・粒度を切り替えできます（凡例の項目クリックで表示ON/OFF）。</div>
"""

SCRIPT_TAIL = """
<script>
(function(){
  const NET_MIN_SPAN = __NET_MIN_SPAN__;
  const NET_PAD_RATIO = __NET_PAD_RATIO__;
  const CURRENT_POINTS = __MAX_POINTS__;
  const STORAGE_KEY = "gold_sentiment_view_v1";

  const RANGES = [
    ["24h", "24時間"],
    ["7d", "7日"],
    ["current", "現行(" + CURRENT_POINTS + "点)"],
    ["30d", "30日"],
    ["90d", "90日"],
    ["all", "全期間"],
  ];
  const TFS = [
    ["raw", "通常"],
    ["4h", "4時間足"],
    ["1d", "日足"],
  ];

  function calcNetRange(values){
    const vals = values.filter(v => v !== null && v !== undefined && !Number.isNaN(v));
    if (!vals.length) return [-50.0, 50.0];
    const lo = Math.min(...vals, 0.0);
    const hi = Math.max(...vals, 0.0);
    const pad = Math.max((hi - lo) * NET_PAD_RATIO, NET_MIN_SPAN / 2);
    return [
      Math.max(-100.0, Math.round((lo - pad) * 10) / 10),
      Math.min(100.0, Math.round((hi + pad) * 10) / 10),
    ];
  }

  function lastValid(arr){
    for (let i = arr.length - 1; i >= 0; i--) {
      if (arr[i] !== null && arr[i] !== undefined) return arr[i];
    }
    return null;
  }

  function minMax(arr){
    const vals = arr.filter(v => v !== null && v !== undefined && !Number.isNaN(v));
    if (!vals.length) return null;
    return [Math.min(...vals), Math.max(...vals)];
  }

  function fmtRange(mm, nd, suffix){
    if (!mm) return "-";
    return mm[0].toFixed(nd) + "〜" + mm[1].toFixed(nd) + (suffix || "");
  }

  function sliceByRange(raw, rangeKey){
    const len = raw.t.length;
    if (!len) return [];
    let startIdx = 0;
    if (rangeKey === "current") {
      startIdx = Math.max(0, len - CURRENT_POINTS);
    } else if (rangeKey === "all") {
      startIdx = 0;
    } else {
      const secMap = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400};
      const span = secMap[rangeKey];
      const lastT = raw.t[len - 1];
      if (span && lastT !== null) {
        const cutoff = lastT - span;
        startIdx = len;
        for (let i = 0; i < len; i++) {
          if (raw.t[i] !== null && raw.t[i] >= cutoff) {
            startIdx = i;
            break;
          }
        }
        if (startIdx >= len) startIdx = Math.max(0, len - 1);
      }
    }
    const idxs = [];
    for (let i = startIdx; i < len; i++) idxs.push(i);
    return idxs;
  }

  function aggregateIndices(raw, idxs, tf){
    if (tf === "raw" || idxs.length === 0) return idxs;
    // JSTの区切りで最後の点を採用（終値ベース）
    const out = [];
    let curBucket = null;
    let curIdx = null;
    for (const i of idxs) {
      const epoch = raw.t[i];
      let bucket;
      if (epoch === null) {
        bucket = "n_" + i;
      } else {
        const jstSec = epoch + 9 * 3600;
        const size = (tf === "4h") ? 4 * 3600 : 86400;
        bucket = Math.floor(jstSec / size);
      }
      if (bucket !== curBucket) {
        if (curIdx !== null) out.push(curIdx);
        curBucket = bucket;
      }
      curIdx = i;
    }
    if (curIdx !== null) out.push(curIdx);
    return out;
  }

  function pickSeries(raw, idxs, useDateOnly){
    const labels = idxs.map(i => {
      const base = useDateOnly ? raw.d[i] : raw.l[i];
      return base + ((!useDateOnly && raw.g[i]) ? " 〜" : "");
    });
    return {
      labels,
      full: idxs.map(i => raw.f[i]),
      t: idxs.map(i => raw.t[i]),
      n: idxs.map(i => raw.n[i]),
      s: idxs.map(i => raw.s[i]),
      u: idxs.map(i => raw.u[i]),
      al: idxs.map(i => raw.al[i]),
      as: idxs.map(i => raw.as[i]),
    };
  }

  function makeHighlightPlugin(getRange){
    return {
      id: "activeRangeShade",
      beforeDatasetsDraw(chart){
        const r = getRange();
        if (!r || r.start === null || r.end === null) return;
        const {ctx, chartArea, scales} = chart;
        const xScale = scales.x;
        if (!chartArea || !xScale) return;
        const x0 = xScale.getPixelForValue(r.start);
        const x1 = xScale.getPixelForValue(r.end);
        let left = Math.max(chartArea.left, Math.min(x0, x1));
        let right = Math.min(chartArea.right, Math.max(x0, x1));
        if (right - left < 4) {
          left = Math.max(chartArea.left, right - 4);
        }
        if (right <= left) return;
        ctx.save();
        ctx.fillStyle = "rgba(78, 161, 255, 0.11)";
        ctx.fillRect(left, chartArea.top, right - left, chartArea.bottom - chartArea.top);
        ctx.strokeStyle = "rgba(78, 161, 255, 0.45)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(left, chartArea.top);
        ctx.lineTo(left, chartArea.bottom);
        ctx.moveTo(right, chartArea.top);
        ctx.lineTo(right, chartArea.bottom);
        ctx.stroke();
        ctx.restore();
      }
    };
  }

  function buildDatasets(ser, isOverview){
    const dense = ser.labels.length > 400;
    const pr = ser.labels.length < 8 ? 3 : 0;
    const mainW = isOverview ? 1.5 : (dense ? 1.4 : 2.0);
    const spotW = isOverview ? 1.4 : (dense ? 1.3 : 1.8);
    return [
      {label:"Net (L-S) %", data:ser.n, yAxisID:"y",
        borderColor:"#4ea1ff", borderWidth:mainW, pointRadius:pr, tension:.15, spanGaps:true},
      {label:"スポット", data:ser.s, yAxisID:"y1",
        borderColor:"#ffb74d", borderWidth:spotW, pointRadius:pr, tension:.15, spanGaps:true},
      {label:"先物 GC=F", data:ser.u, yAxisID:"y1",
        borderColor:"#a1793c", borderWidth:1.1, borderDash:[2,3], pointRadius:0,
        tension:.15, spanGaps:true},
      {label:"平均L建値", data:ser.al, yAxisID:"y1",
        borderColor:"#66bb6a", borderWidth:1, borderDash:[4,3], pointRadius:0, spanGaps:true},
      {label:"平均S建値", data:ser.as, yAxisID:"y1",
        borderColor:"#ef5350", borderWidth:1, borderDash:[4,3], pointRadius:0, spanGaps:true},
    ];
  }

  function buildOptions(ser, ymin, ymax, isOverview){
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: {mode: "index", intersect: false},
      scales: {
        x: {
          ticks: {color: "#888", maxTicksLimit: isOverview ? 8 : 6, maxRotation: 0},
          grid: {color: "#222"},
        },
        y: {
          position: "left",
          min: ymin,
          max: ymax,
          ticks: {color: "#4ea1ff"},
          grid: {color: c => c.tick.value === 0 ? "#666" : "#222"},
        },
        y1: {
          position: "right",
          ticks: {color: "#ffb74d"},
          grid: {drawOnChartArea: false},
        },
      },
      plugins: {
        legend: {
          labels: {color: "#ccc", boxWidth: 12, font: {size: 11}},
        },
        tooltip: {
          callbacks: {
            title(items){
              if (!items.length) return "";
              const idx = items[0].dataIndex;
              return (ser.full[idx] || items[0].label) + " JST";
            }
          }
        }
      }
    };
  }

  function loadPref(){
    const params = new URLSearchParams(location.search);
    const pr = params.get("range");
    const pt = params.get("tf");
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}"); } catch(e){}
    const validR = new Set(RANGES.map(x => x[0]));
    const validT = new Set(TFS.map(x => x[0]));
    const range = validR.has(pr) ? pr : (validR.has(saved.range) ? saved.range : "current");
    const tf = validT.has(pt) ? pt : (validT.has(saved.tf) ? saved.tf : "raw");
    const ovTf = validT.has(saved.ovTf) ? saved.ovTf : "4h";
    return {range, tf, ovTf};
  }

  function savePref(pref){
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(pref)); } catch(e){}
  }

  function initInstrument(cid, raw){
    const pref = loadPref();
    const rangeBar = document.getElementById("rng_" + cid);
    const tfBar = document.getElementById("tf_" + cid);
    const ovTfBar = document.getElementById("ovtf_" + cid);
    const infoEl = document.getElementById("info_" + cid);
    const ovInfoEl = document.getElementById("ovinfo_" + cid);

    let mainChart = null;
    let ovChart = null;
    let activeTimeBounds = {startT: null, endT: null};
    let ovTimes = [];

    function renderButtons(container, items, activeKey, onClick){
      container.querySelectorAll("button").forEach(b => b.remove());
      for (const [k, label] of items) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn" + (k === activeKey ? " active" : "");
        btn.textContent = label;
        btn.addEventListener("click", () => onClick(k));
        container.appendChild(btn);
      }
    }

    function updateHighlight(){
      if (!ovChart || !ovTimes.length || activeTimeBounds.startT === null) return;
      ovChart.update("none");
    }

    function findOvIndexRange(){
      if (!ovTimes.length || activeTimeBounds.startT === null || activeTimeBounds.endT === null) {
        return {start: null, end: null};
      }
      let s = 0;
      let e = ovTimes.length - 1;
      for (let i = 0; i < ovTimes.length; i++) {
        if (ovTimes[i] !== null && ovTimes[i] >= activeTimeBounds.startT) { s = i; break; }
      }
      for (let i = ovTimes.length - 1; i >= 0; i--) {
        if (ovTimes[i] !== null && ovTimes[i] <= activeTimeBounds.endT) { e = i; break; }
      }
      if (e < s) e = s;
      return {start: s, end: e};
    }

    function hiddenStates(chart){
      if (!chart) return null;
      return chart.data.datasets.map((_, i) => !chart.isDatasetVisible(i));
    }

    function applyHidden(chart, states){
      if (!chart || !states) return;
      states.forEach((hid, i) => {
        if (hid && chart.data.datasets[i]) chart.setDatasetVisibility(i, false);
      });
    }

    function renderMain(){
      const rawIdxs = sliceByRange(raw, pref.range);
      const idxs = aggregateIndices(raw, rawIdxs, pref.tf);
      const useDateOnly = pref.tf === "1d" || pref.range === "all" || pref.range === "90d" || pref.range === "30d";
      const ser = pickSeries(raw, idxs, useDateOnly);
      const [ymin, ymax] = calcNetRange(ser.n);

      if (ser.t.length) {
        activeTimeBounds = {startT: ser.t[0], endT: ser.t[ser.t.length - 1]};
        const netMM = minMax(ser.n);
        const spotMM = minMax(ser.s);
        const priceSrc = spotMM ? spotMM : minMax(ser.u);
        const priceLbl = spotMM ? "スポット" : "先物";
        infoEl.innerHTML =
          `表示中：<b>${ser.full[0]}</b> 〜 <b>${ser.full[ser.full.length - 1]}</b> JST` +
          `（<b>${ser.labels.length}</b>点） ／ Net <b>${fmtRange(netMM, 1, "%")}</b>` +
          ` ／ ${priceLbl} <b>${fmtRange(priceSrc, 1, "")}</b>`;
      } else {
        activeTimeBounds = {startT: null, endT: null};
        infoEl.textContent = "表示対象のデータがありません。";
      }

      const hid = hiddenStates(mainChart);
      if (mainChart) mainChart.destroy();
      mainChart = new Chart(document.getElementById("c_" + cid), {
        type: "line",
        data: {labels: ser.labels, datasets: buildDatasets(ser, false)},
        options: buildOptions(ser, ymin, ymax, false),
      });
      applyHidden(mainChart, hid);
      if (hid) mainChart.update("none");

      renderButtons(rangeBar, RANGES, pref.range, k => {
        pref.range = k;
        savePref(pref);
        renderMain();
        updateHighlight();
      });
      renderButtons(tfBar, TFS, pref.tf, k => {
        pref.tf = k;
        savePref(pref);
        renderMain();
        updateHighlight();
      });
    }

    function renderOverview(){
      const allIdxs = sliceByRange(raw, "all");
      const idxs = aggregateIndices(raw, allIdxs, pref.ovTf);
      const ser = pickSeries(raw, idxs, true);
      ovTimes = ser.t;
      const [ymin, ymax] = calcNetRange(ser.n);

      if (ser.t.length) {
        const netMM = minMax(ser.n);
        const spotMM = minMax(ser.s);
        const priceSrc = spotMM ? spotMM : minMax(ser.u);
        const priceLbl = spotMM ? "スポット" : "先物";
        ovInfoEl.innerHTML =
          `全期間：<b>${ser.full[0]}</b> 〜 <b>${ser.full[ser.full.length - 1]}</b> JST` +
          `（<b>${ser.labels.length}</b>点） ／ Net <b>${fmtRange(netMM, 1, "%")}</b>` +
          ` ／ ${priceLbl} <b>${fmtRange(priceSrc, 1, "")}</b>` +
          `（青枠＝上のメイン表示範囲）`;
      } else {
        ovInfoEl.textContent = "";
      }

      const hid = hiddenStates(ovChart);
      if (ovChart) ovChart.destroy();
      ovChart = new Chart(document.getElementById("ov_" + cid), {
        type: "line",
        data: {labels: ser.labels, datasets: buildDatasets(ser, true)},
        options: buildOptions(ser, ymin, ymax, true),
        plugins: [makeHighlightPlugin(findOvIndexRange)],
      });
      applyHidden(ovChart, hid);
      if (hid) ovChart.update("none");

      renderButtons(ovTfBar, TFS, pref.ovTf, k => {
        pref.ovTf = k;
        savePref(pref);
        renderOverview();
      });
    }

    renderMain();
    renderOverview();
  }

  window.__GOLD_DATA__ = window.__GOLD_DATA__ || {};
  for (const [cid, raw] of Object.entries(window.__GOLD_DATA__)) {
    initInstrument(cid, raw);
  }
})();
</script>
"""


def jst(iso, fmt="%m/%d %H:%M"):
    try:
        return datetime.fromisoformat(iso).astimezone(JST).strftime(fmt)
    except Exception:
        return iso


def to_epoch(iso):
    try:
        t = datetime.fromisoformat(iso)
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return int(t.timestamp())
    except Exception:
        return None


def ts(r):
    """snapshot_time を datetime に。失敗はNone"""
    try:
        return datetime.fromisoformat(r.get("snapshot_time", ""))
    except Exception:
        return None


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rnum(v, nd=2):
    n = fnum(v)
    return round(n, nd) if n is not None else None


def fmt(v, nd=1):
    n = fnum(v)
    return f"{n:.{nd}f}" if n is not None else "-"


def pct(r, nd=1):
    """相対変化率を符号つき％で表示"""
    return f"{r * 100:+.{nd}f}%" if r is not None else "-"


def dom_id(inst):
    return re.sub(r"[^A-Za-z0-9_]", "_", str(inst))


def still_key(r):
    return tuple((r.get(k) or "").strip() for k in STILL_KEYS)


def frozen_flags(rs):
    """建玉が動かない連続ブロック（週末・市場停止）に含まれる行にTrueを立てる。
    ブロック先頭は「動いていた最後の値」なので生かし、以降の重複行だけを停止扱いにする"""
    flags = [False] * len(rs)
    i = 0
    n = len(rs)
    while i < n:
        j = i + 1
        key = still_key(rs[i])
        while j < n and still_key(rs[j]) == key:
            j += 1
        if j - i >= COLLAPSE_MIN:
            for k in range(i + 1, j):
                flags[k] = True
        i = j
    return flags


def collapse(rs):
    """建玉が動かない連続ブロックを最初と最後の2点に畳む"""
    out = []
    i = 0
    n = len(rs)
    while i < n:
        j = i + 1
        key = still_key(rs[i])
        while j < n and still_key(rs[j]) == key:
            j += 1
        block = rs[i:j]
        if len(block) >= COLLAPSE_MIN:
            head = dict(block[0])
            head["_gap"] = len(block) - 2
            out.append(head)
            out.append(dict(block[-1]))
        else:
            out.extend(dict(b) for b in block)
        i = j
    return out


def split_price(r):
    """(スポット, 先物) を返す。
    price_src が空の行は旧仕様＝price に先物が入っているため先物側へ回す"""
    src = (r.get("price_src") or "").strip()
    p = fnum(r.get("price"))
    f = fnum(r.get("price_fut"))
    if src:
        return p, f
    return None, (f if f is not None else p)


def ref_price(r):
    """判定に使う価格。スポット優先、無ければ先物で代用"""
    s, f = split_price(r)
    return s if s is not None else f


def last_valid(seq):
    for v in reversed(seq):
        if v is not None:
            return v
    return None


# ---------- 比較対象の決定 ----------
def lookback_index(times, i):
    """rows[i] の比較対象となる行の添字を返す。取れなければNone。

    t_target = times[i] - LOOKBACK_HOURS とし、t_target 以下で最も新しい行を選ぶ。
    後ろ向きに限ることで同着が発生せず、実効比較幅が3時間を下回ることもない。
    ズレが LOOKBACK_TOL_MIN を超える場合は「比較幅の欠落」として判定しない。"""
    t = times[i]
    if t is None:
        return None
    target = t - timedelta(hours=LOOKBACK_HOURS)
    for k in range(i - 1, -1, -1):
        tk = times[k]
        if tk is None:
            continue
        if tk <= target:
            gap_min = (target - tk).total_seconds() / 60.0
            return k if gap_min <= LOOKBACK_TOL_MIN else None
    return None


def eff_hours(times, i, p):
    """実際に使われた比較幅（時間）。3.0 か 4.0 のどちらかになる"""
    if p is None or times[i] is None or times[p] is None:
        return None
    return (times[i] - times[p]).total_seconds() / 3600.0


# ---------- 判定 ----------
def rel(cur, prev):
    """相対変化率を返す。判定不能はNone"""
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / abs(prev)


def dir3(cur, prev, thr):
    """相対変化から +1 / 0 / -1 を返す。判定不能はNone"""
    r = rel(cur, prev)
    if r is None:
        return None
    if r > thr:
        return 1
    if r < -thr:
        return -1
    return 0


# (Δロング量, Δショート量) -> (ラベル, 想定方向, 説明)
VERDICT = {
    (1, 0): ("売り目線", "sell", "買いが溜まっている＝下落の燃料"),
    (1, -1): ("売り目線（両側）", "sell", "買い増加かつ売り減少。偏りが加速"),
    (0, 1): ("買い目線", "buy", "売りが溜まっている＝上昇の燃料"),
    (-1, 1): ("買い目線（両側）", "buy", "売り増加かつ買い減少。偏りが加速"),
    (-1, 0): ("燃料消費・下落側", None, "ロングが投げている最中"),
    (0, -1): ("燃料消費・上昇側", None, "ショートが焼かれている最中"),
    (1, 1): ("対立激化", None, "総建玉が膨張。どちらかが必ず焼かれる"),
    (-1, -1): ("手仕舞い", None, "両者が撤退。材料に乏しい"),
    (0, 0): ("動意なし", None, "建玉に目立った動きなし"),
}


def flow_tag(side, d_avg, d_vol, price, avg):
    """平均建値の動きだけでは新規か決済か決まらないため、
    建玉量の増減と「現値が平均建値のどちら側にあるか」を併用して切り分ける。
    新規注文は現値で入るので、平均は必ず現値の側へ引かれる。"""
    if None in (d_avg, d_vol, price, avg) or d_avg == 0 or price == avg:
        return None
    toward = (d_avg > 0) == (price > avg)
    if toward and d_vol > 0:
        return f"新規流入{side}"
    if toward and d_vol < 0:
        return f"{side}深い建玉が撤退"
    if (not toward) and d_vol < 0:
        return f"{side}浅い建玉が撤退"
    if (not toward) and d_vol > 0:
        return f"{side}建値が現値と逆行"
    return None


def judge(rows, times, i, p):
    """rows[i] 時点の判定。p は lookback_index の結果。判定不能ならNone"""
    if p is None:
        return None
    cur, prev = rows[i], rows[p]
    rl = rel(fnum(cur.get("long_vol")), fnum(prev.get("long_vol")))
    rs_ = rel(fnum(cur.get("short_vol")), fnum(prev.get("short_vol")))
    if rl is None or rs_ is None:
        return None

    def to_dir(r):
        return 1 if r > VOL_THR else (-1 if r < -VOL_THR else 0)

    dl, ds = to_dir(rl), to_dir(rs_)
    label, bias, desc = VERDICT[(dl, ds)]
    tags = []
    pz = ref_price(cur)
    al, as_ = fnum(cur.get("avg_long_price")), fnum(cur.get("avg_short_price"))

    # 新規参入か手仕舞いかの切り分け
    for key, side, avg, dv in (
        ("avg_long_price", "L", al, dl),
        ("avg_short_price", "S", as_, ds),
    ):
        d_avg = dir3(fnum(cur.get(key)), fnum(prev.get(key)), AVG_THR)
        t = flow_tag(side, d_avg, dv, pz, avg)
        if t:
            tags.append(t)

    # 建値帯への接近と突破（突破は直前の1行との比較。今回は変更しない）
    if pz is not None:
        dists = [abs(pz - a) for a in (al, as_) if a is not None]
        if dists and min(dists) <= NEAR_DIST:
            tags.append("建値帯に接近")
        pp = ref_price(rows[i - 1]) if i >= 1 else None
        pal = fnum(rows[i - 1].get("avg_long_price")) if i >= 1 else None
        pas = fnum(rows[i - 1].get("avg_short_price")) if i >= 1 else None
        for a, b, nm in ((al, pal, "L"), (as_, pas, "S")):
            if None not in (a, b, pz, pp) and (pz - a) * (pp - b) < 0:
                tags.append(f"建値帯を突破{nm}")

    # 偏り極大：これまでの記録の最大／最小圏
    nets = [fnum(r.get("net_vol_pct")) for r in rows[: i + 1]]
    nets = [v for v in nets if v is not None]
    n = fnum(cur.get("net_vol_pct"))
    if n is not None and len(nets) >= 10:
        if n >= max(nets):
            tags.append("偏り極大（買い側）")
        elif n <= min(nets):
            tags.append("偏り極大（売り側）")

    return {"label": label, "bias": bias, "desc": desc, "tags": tags,
            "d_long": rl, "d_short": rs_,
            "lb_hours": eff_hours(times, i, p)}


def window_ok(i, k, h, times, frozen):
    """判定時点iからk（=i+h）までの窓が検証に使えるかを見る。"""
    ti, tk = times[i], times[k]
    if ti is None or tk is None:
        return False
    if abs((tk - ti).total_seconds() - h * 3600) > 60:
        return False
    return not any(frozen[x] for x in range(i, k + 1))


def verify(rows, judges, h, times, frozen):
    """判定のh時間後の値動きと突き合わせる。(的中リスト, 除外の内訳) を返す"""
    out = []
    st = {"bias": 0, "pending": 0, "gap": 0, "flat": 0}
    for i, j in enumerate(judges):
        if not j:
            continue
        if not j["bias"]:
            st["bias"] += 1
            continue
        k = i + h
        if k >= len(rows):
            st["pending"] += 1
            continue
        if not window_ok(i, k, h, times, frozen):
            st["gap"] += 1
            continue
        d = dir3(ref_price(rows[k]), ref_price(rows[i]), PRICE_THR)
        if not d:
            st["flat"] += 1
            continue
        out.append((d > 0) == (j["bias"] == "buy"))
    return out, st


def rate(hits):
    """母数が小さいうちは％を出さない。偶然と区別がつかないため"""
    n = len(hits)
    if n == 0:
        return "集計中（n=0）"
    ok = sum(1 for h in hits if h)
    if n < MIN_N_FOR_RATE:
        return f"集計中（{ok}/{n}）"
    return f"{ok}/{n}（{ok / n * 100:.0f}%）"


def vol_stats(rows, times, lb_idx, key):
    """|Δ建玉| の分布。閾値VOL_THRが妥当かを見るための材料。
    判定と同じ比較規則を使う（ここを揃えないと診断行と判定がズレる）"""
    vals = []
    for i in range(len(rows)):
        p = lb_idx[i]
        if p is None:
            continue
        r = rel(fnum(rows[i].get(key)), fnum(rows[p].get(key)))
        if r is not None and r != 0:
            vals.append(abs(r))
    if not vals:
        return None
    vals.sort()

    def q(pq):
        return vals[min(len(vals) - 1, int(len(vals) * pq))]

    return {"n": len(vals), "med": q(0.5), "p75": q(0.75),
            "over": sum(1 for v in vals if v > VOL_THR)}


def stat_line(vs, side):
    if not vs:
        return f"{side} －"
    return (f"{side} 中央値{vs['med'] * 100:.2f}%・上位25%{vs['p75'] * 100:.2f}%・"
            f"閾値超え{vs['over']}/{vs['n']}点")


def save(html):
    os.makedirs(OUT_DIR, exist_ok=True)
    open(os.path.join(OUT_DIR, ".nojekyll"), "w").close()
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print("wrote", os.path.join(OUT_DIR, "index.html"))


def load():
    if not os.path.exists(CSV_PATH) or os.path.getsize(CSV_PATH) == 0:
        return []
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_payload(rs):
    """collapse 済みの全行をコンパクトな並列配列JSONに変換する"""
    t_arr, l_arr, d_arr, f_arr, g_arr = [], [], [], [], []
    n_arr, s_arr, u_arr, al_arr, as_arr = [], [], [], [], []
    for r in rs:
        iso = r.get("snapshot_time", "")
        t_arr.append(to_epoch(iso))
        l_arr.append(jst(iso, "%m/%d %H:%M"))
        d_arr.append(jst(iso, "%m/%d"))
        f_arr.append(jst(iso, "%Y/%m/%d %H:%M"))
        g_arr.append(1 if r.get("_gap") else 0)
        nv = fnum(r.get("net_vol_pct"))
        n_arr.append(round(nv, 2) if nv is not None else rnum(r.get("net_pct"), 2))
        s, u = split_price(r)
        s_arr.append(round(s, 1) if s is not None else None)
        u_arr.append(round(u, 1) if u is not None else None)
        al_arr.append(rnum(r.get("avg_long_price"), 2))
        as_arr.append(rnum(r.get("avg_short_price"), 2))
    return {
        "t": t_arr,
        "l": l_arr,
        "d": d_arr,
        "f": f_arr,
        "g": g_arr,
        "n": n_arr,
        "s": s_arr,
        "u": u_arr,
        "al": al_arr,
        "as": as_arr,
    }


rows = load()
if not rows:
    save(HEAD + "<p>まだデータがありません。</p></body></html>")
    raise SystemExit(0)

rows.sort(key=lambda r: r.get("snapshot_time", ""))
by_inst = defaultdict(list)
for r in rows:
    by_inst[r.get("instrument", "?")].append(r)

html = HEAD
data_scripts = []
for inst, all_rows in by_inst.items():
    cid = dom_id(inst)
    times = [ts(r) for r in all_rows]
    lb_idx = [lookback_index(times, i) for i in range(len(all_rows))]
    judges = [judge(all_rows, times, i, lb_idx[i]) for i in range(len(all_rows))]
    cur = next((j for j in reversed(judges) if j), None)
    frozen = frozen_flags(all_rows)

    res = {}
    for h, name in HORIZONS:
        hits, st = verify(all_rows, judges, h, times, frozen)
        res[h] = {"hits": hits, "st": st}

    n_all = len(all_rows)
    n_judged = sum(1 for j in judges if j)
    n_lb_gap = sum(1 for x in lb_idx if x is None)
    n_bias = sum(1 for j in judges if j and j["bias"])
    n_frozen = sum(1 for f in frozen if f)

    # 実効比較幅の内訳（3.0時間／4.0時間）
    eff = defaultdict(int)
    for j in judges:
        if j and j["lb_hours"] is not None:
            eff[round(j["lb_hours"], 1)] += 1
    eff_txt = " ／ ".join(f"{h:.1f}時間{c}点" for h, c in sorted(eff.items())) or "－"

    vsl = vol_stats(all_rows, times, lb_idx, "long_vol")
    vss = vol_stats(all_rows, times, lb_idx, "short_vol")

    rs_all = collapse(all_rows)
    rs_cur = rs_all[-MAX_POINTS:]
    print(f"{inst}: {len(all_rows)} rows -> collapsed {len(rs_all)} points "
          f"(current {len(rs_cur)}), judged {n_judged}, lb_gap {n_lb_gap}, "
          f"bias {n_bias}, frozen {n_frozen}")
    print(f"  effective lookback: {eff_txt}")
    for h, name in HORIZONS:
        s = res[h]["st"]
        print(f"  {name}: verified {len(res[h]['hits'])}, "
              f"pending {s['pending']}, gap {s['gap']}, flat {s['flat']}")

    last = rs_all[-1]
    payload = build_payload(rs_all)
    ls, lf = last_valid(payload["s"]), last_valid(payload["u"])
    basis = f"／ 乖離 <b>{lf - ls:+.1f}</b>" if (ls is not None and lf is not None) else ""
    la, sa = last_valid(payload["al"]), last_valid(payload["as"])
    pl = f"ロング勢 <b>{ls - la:+.1f}</b>" if (ls is not None and la is not None) else ""
    ps = f"ショート勢 <b>{sa - ls:+.1f}</b>" if (ls is not None and sa is not None) else ""
    hz_txt = " ／ ".join(f"{name} {rate(res[h]['hits'])}" for h, name in HORIZONS)
    diag_hz = "<br>".join(
        f"　{name}後：検証<b>{len(res[h]['hits'])}</b>点"
        f"（未確定{res[h]['st']['pending']}"
        f"／窓の欠落{res[h]['st']['gap']}"
        f"／価格±{PRICE_THR * 100:.2f}%未満{res[h]['st']['flat']}）"
        for h, name in HORIZONS
    )

    if cur:
        card = f"""<div class="card">
<div class="label">【{cur['label']}】</div>
<div class="tags">{' '.join('［' + t + '］' for t in cur['tags']) or '－'}</div>
<div class="note">{cur['desc']}<br>
Δ建玉（{LOOKBACK_HOURS}時間前比・閾値±{VOL_THR * 100:.0f}%）：ロング <b>{pct(cur['d_long'], 2)}</b>　ショート <b>{pct(cur['d_short'], 2)}</b><br>
{pl}　{ps}<br>
仮説の一致率：{hz_txt}</div>
<div class="diag">検証の内訳：判定{n_all}点（うち市場停止{n_frozen}点／比較幅の欠落{n_lb_gap}点） → 方向あり{n_bias}点<br>
実効比較幅：{eff_txt}<br>
{diag_hz}<br>
|Δ建玉|の分布（動きのあった点のみ）：{stat_line(vsl, 'L')} ／ {stat_line(vss, 'S')}</div>
</div>"""
    else:
        card = '<div class="card"><div class="note">判定に必要なデータが不足しています。</div></div>'

    html += f"""<h2>{inst}</h2>
<div class="val">{jst(last.get("snapshot_time",""))} JST ／ Net <b>{fmt(payload["n"][-1], 2)}</b>％ ／ スポット <b>{fmt(ls, 1)}</b> ／ 先物 {fmt(lf, 1)} {basis}<br>
ロング {fmt(last.get("long_pct"), 1)}％・ショート {fmt(last.get("short_pct"), 1)}％ ／ 平均建値 L {fmt(last.get("avg_long_price"), 1)}・S {fmt(last.get("avg_short_price"), 1)}</div>
{card}
<div class="controls">
  <div class="btn-group" id="rng_{cid}"><span class="grp-label">期間</span></div>
  <div class="btn-group" id="tf_{cid}"><span class="grp-label">粒度</span></div>
</div>
<div class="range-info" id="info_{cid}"></div>
<div class="wrap"><canvas id="c_{cid}"></canvas></div>
<div class="sep"></div>
<h3>
  <span>全期間（全体俯瞰）</span>
  <span class="btn-group" id="ovtf_{cid}"><span class="grp-label">粒度</span></span>
</h3>
<div class="range-info" id="ovinfo_{cid}"></div>
<div class="wrap-all"><canvas id="ov_{cid}"></canvas></div>
"""
    data_scripts.append(
        f"window.__GOLD_DATA__[{json.dumps(cid)}] = "
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))};"
    )

html += "<script>window.__GOLD_DATA__ = {};\n" + "\n".join(data_scripts) + "\n</script>\n"
html += (
    SCRIPT_TAIL
    .replace("__NET_MIN_SPAN__", str(NET_MIN_SPAN))
    .replace("__NET_PAD_RATIO__", str(NET_PAD_RATIO))
    .replace("__MAX_POINTS__", str(MAX_POINTS))
)
html += "</body></html>\n"
save(html)
