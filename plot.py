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
