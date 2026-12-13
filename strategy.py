"""拉盤後分批放空（pump fade）策略：事件偵測 + 單筆交易模擬。

回測與每小時掃描共用這一份，確保網頁提示和回測規則完全一致。
所有計算都用 1 小時 K 線；8h / 12h / 日線只用在「量能確認」版本（B 版）判斷進場時機。
"""
import bisect

H = 3600_000

DEFAULTS = {
    # ---- 事件偵測：先盤整、再爆量拉盤 ----
    "box_hours": 168,          # 盤整區長度（小時）＝ 7 天
    "pump_window": 48,         # 拉盤允許花多久（小時）；盤整區取拉盤前的區間
    "box_max_width": 0.30,     # 盤整區高低差上限（30%）
    "k_trigger": 3.0,          # 價格到盤整區 Fib 3 倍延伸才算拉盤
    "min_pump": 0.50,          # 而且至少比盤整區高點多漲 50%
    "rvol_min": 5.0,           # 近 24 小時（或近 4 小時換算一天）成交量 ≥ 盤整期平均的幾倍
    "min_turnover24": 2_000_000,  # 近 24 小時成交額至少 200 萬 USDT（太小的不碰）
    "cooldown_hours": 336,     # 同一個幣 14 天內只算一次
    # ---- 進場 ----
    "variant": "A",            # A＝一偵測到就掛好分批空單；B＝等 8h/12h/日線量縮確認後才進
    "tf": "8h",                # B 版用的確認週期
    "ladder": [5, 8, 12],      # 分批放空的 Fib 延伸倍數（0＝盤整低點，1＝盤整高點）
    "weights": [0.3, 0.3, 0.4],  # 每批占總部位比例
    "entry_window": 96,        # 偵測後幾小時內沒成交就取消
    "exh_ratio": 0.5,          # B 版：確認 K 棒的量 ≤ 期間最大量的幾成
    "wick_min": 0.05,          # B 版：或上影線 ≥ 5%（收黑也算）
    # ---- 出場 ----
    "stop_pct": 0.25,          # 停損＝計畫均價上方 25%（且至少高於最高一批 3%）
    "stop_min_above_top": 0.03,
    "tp1_frac": 0.5,           # 第一目標：均價往盤整區高點回落 50%
    "tp1_close": 0.6,          # 第一目標平掉 60%
    "trail_pct": 0.10,         # 剩下 40% 用移動停損（離最低點反彈 10% 出場）
    "max_hold": 168,           # 第一批成交後最多抱 7 天
    # ---- 成本 ----
    "maker_fee": 0.0002,
    "taker_fee": 0.00055,
    "slip": 0.003,             # 停損與市價單滑價 0.3%（小幣流動性差）
}

TF_HOURS = {"8h": 8, "12h": 12, "1d": 24}


def arrays(df):
    return (df["o"].to_numpy(float), df["h"].to_numpy(float), df["l"].to_numpy(float),
            df["c"].to_numpy(float), df["v"].to_numpy(float), df["ts"].to_numpy("int64"))


def detect_events(df, P, only_after_index=0):
    """找出「盤整後爆量拉盤」的時間點（pandas DataFrame 版，回測用）。"""
    if df is None:
        return []
    return detect_events_lite(df["ts"].tolist(), df["h"].tolist(), df["l"].tolist(),
                              df["v"].tolist(), df["t"].tolist(), P, only_after_index)


def _rolling_ext(x, n, take_max):
    """長度 n 的滾動最大／最小值；前 n-1 個為 None。"""
    from collections import deque
    out, dq = [None] * len(x), deque()
    for i, val in enumerate(x):
        while dq and ((x[dq[-1]] <= val) if take_max else (x[dq[-1]] >= val)):
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        if i >= n - 1:
            out[i] = x[dq[0]]
    return out


def detect_events_lite(ts, h, l, v, t, P, only_after_index=0):
    """純 Python 版（不需要 pandas/numpy），手機和電腦共用同一套判斷。"""
    B, W = int(P["box_hours"]), int(P["pump_window"])
    n = len(h)
    if n < B + W + 30:
        return []
    hmax = _rolling_ext(h, B, True)
    lmin = _rolling_ext(l, B, False)
    pv, pt = [0.0], [0.0]
    for a, b in zip(v, t):
        pv.append(pv[-1] + a)
        pt.append(pt[-1] + b)
    out, last = [], -10 ** 9
    for i in range(B + W, n):
        j = i - W - 1                      # 盤整區最後一根（拉盤前）
        bh, bl = hmax[j], lmin[j]
        if bh is None or bl is None or bl <= 0:
            continue
        width = bh / bl - 1
        span = bh - bl
        if not (0 < width <= P["box_max_width"]):
            continue
        if h[i] < bl + P["k_trigger"] * span or h[i] < bh * (1 + P["min_pump"]):
            continue
        vbase = (pv[j + 1] - pv[j + 1 - B]) / B * 24
        if vbase <= 0:
            continue
        v24 = pv[i + 1] - pv[i + 1 - 24]
        v4x6 = (pv[i + 1] - pv[i - 3]) * 6   # 最近 4 小時的量換算成一天，抓得到急拉
        vnow = max(v24, v4x6)
        t24 = pt[i + 1] - pt[i + 1 - 24]
        if vnow < P["rvol_min"] * vbase or t24 < P["min_turnover24"]:
            continue
        if i - last < P["cooldown_hours"]:
            continue
        last = i
        if i < only_after_index:
            continue
        out.append({"i": i, "ts": int(ts[i]), "bl": float(bl), "bh": float(bh), "width": width,
                    "rvol": vnow / vbase, "turnover24": t24})
    return out


def plan(ev, P):
    span = ev["bh"] - ev["bl"]
    lv = [ev["bl"] + e * span for e in P["ladder"]]
    w = list(P["weights"])
    s = sum(w)
    w = [x / s for x in w]
    avg = 1.0 / sum(wi / p for wi, p in zip(w, lv))
    stop = max(avg * (1 + P["stop_pct"]), lv[-1] * (1 + P["stop_min_above_top"]))
    plan_loss = sum(wi * (stop / p - 1) for wi, p in zip(w, lv))  # 全部成交後打到停損，虧總名目的比例
    tp1_plan = avg - P["tp1_frac"] * (avg - ev["bh"])
    return {"levels": lv, "weights": w, "avg": avg, "stop": stop, "plan_loss": plan_loss,
            "tp1": tp1_plan, "tp2": ev["bh"], "worst_dist": stop / lv[0] - 1}


def activation_index(A, ev, P):
    """B 版：事件後第一根『量縮或上影/收黑』的確認 K 棒收盤後才開始進場。"""
    o, h, l, c, v, ts = A
    tfms = TF_HOURS[P["tf"]] * H
    n = len(o)
    deadline = min(n - 1, ev["i"] + int(P["entry_window"]))
    # 從事件所在的確認 K 棒開頭開始累計
    start_bar = ev["ts"] - ev["ts"] % tfms
    i = ev["i"]
    while i > 0 and ts[i - 1] >= start_bar:
        i -= 1
    peak = 0.0
    bo = bh_ = bc = bv = None
    while i <= deadline:
        if bo is None:
            bo, bh_, bv = o[i], h[i], 0.0
        bh_ = max(bh_, h[i])
        bv += v[i]
        bc = c[i]
        if (ts[i] + H) % tfms == 0:  # 這根確認 K 棒收盤
            peak = max(peak, bv)
            if i >= ev["i"]:
                wick = (bh_ - max(bo, bc)) / bh_ if bh_ > 0 else 0
                exhausted = bv <= P["exh_ratio"] * peak
                rejection = bc < bo or wick >= P["wick_min"]
                if exhausted and rejection:
                    return i + 1 if i + 1 < n else None, "ok"
            bo = None
        i += 1
    if deadline >= n - 1:
        return None, "waiting"
    return None, "expired"


def simulate(A, ev, P, fund_ts=None, fund_rate=None):
    """模擬一個事件的分批空單。pnl 以「計畫總名目部位」為 1 計算。"""
    o, h, l, c, v, ts = A
    n = len(o)
    pl = plan(ev, P)
    lv, w, stop = pl["levels"], pl["weights"], pl["stop"]
    res = {"symbol": ev.get("symbol"), "event_ts": ev["ts"], "bl": ev["bl"], "bh": ev["bh"],
           "levels": lv, "stop": stop, "plan_loss": pl["plan_loss"], "worst_dist": pl["worst_dist"],
           "status": "no_trade", "reason": "", "fills": [], "pnl": 0.0, "R": 0.0}
    if P["variant"] == "B":
        start, why = activation_index(A, ev, P)
        if start is None:
            res["status"] = "waiting" if why == "waiting" else "no_trade"
            res["reason"] = "等待量縮確認" if why == "waiting" else "期限內沒有量縮確認"
            return res
    else:
        start = ev["i"] + 1
        if start >= n:
            res["status"], res["reason"] = "waiting", "剛觸發，等下一根"
            return res
    deadline = ev["i"] + int(P["entry_window"])
    taker, maker, slip = P["taker_fee"], P["maker_fee"], P["slip"]

    filled = [False] * len(lv)
    E = Q = 0.0          # 未平倉名目（以成交價計）與數量
    pnl = 0.0
    tp1_done = False
    cur_stop = stop
    trail_low = None
    first_fill = last_fill = None
    mae = 0.0
    fi = 0
    if fund_ts is not None and len(fund_ts):
        fi = bisect.bisect_left(list(fund_ts), ts[start])

    def close(frac, px, fee):
        nonlocal E, Q, pnl
        qn = Q * frac
        pnl += E * frac - qn * px - qn * px * fee
        E -= E * frac
        Q -= qn

    i = start
    exit_i = None
    reason = None
    while i < n:
        # 資金費率：持有空單時，費率為正收錢、為負付錢
        if fund_ts is not None and Q > 0:
            while fi < len(fund_ts) and fund_ts[fi] < ts[i] + H:
                if fund_ts[fi] >= ts[i]:
                    pnl += fund_rate[fi] * Q * o[i]
                fi += 1
        elif fund_ts is not None:
            while fi < len(fund_ts) and fund_ts[fi] < ts[i] + H:
                fi += 1
        # 分批空單成交
        # 開盤價離停損不到 5% 就不新增空單（價格已衝過計畫，進場等於沒有停損空間）
        if not tp1_done and i <= deadline and o[i] < cur_stop / 1.05:
            for k in range(len(lv)):
                if not filled[k] and h[i] >= lv[k] and lv[k] < cur_stop:
                    px = max(lv[k], o[i])
                    fee = taker if (P["variant"] == "B" and i == start and o[i] >= lv[k]) else maker
                    filled[k] = True
                    E += w[k]
                    Q += w[k] / px
                    pnl -= w[k] * fee
                    res["fills"].append((int(ts[i]), float(px)))
                    last_fill = i
                    if first_fill is None:
                        first_fill = i
        if Q <= 0 and not tp1_done:
            if i >= deadline:
                res["status"], res["reason"] = "no_trade", "期限內沒碰到掛單價"
                return res
            i += 1
            continue
        avg = E / Q if Q > 0 else 0
        if Q > 0:
            mae = max(mae, h[i] / avg - 1)
        # 停損 / 移動停損（用前一根以前的低點，避免偷看）
        stop_now = cur_stop if not tp1_done else min(cur_stop, trail_low * (1 + P["trail_pct"]))
        if h[i] >= stop_now:
            close(1.0, max(stop_now, o[i]) * (1 + slip), taker)
            reason, exit_i = ("stop" if not tp1_done else "trail"), i
            break
        if not tp1_done:
            if i > last_fill:
                tp1 = avg - P["tp1_frac"] * (avg - ev["bh"])
                if l[i] <= tp1:
                    close(P["tp1_close"], min(tp1, o[i]), maker)
                    tp1_done = True
                    cur_stop = avg  # 剩下部位停損移到成本
                    trail_low = l[i]
        else:
            if l[i] <= ev["bh"]:
                close(1.0, min(ev["bh"], o[i]), maker)
                reason, exit_i = "tp2", i
                break
            trail_low = min(trail_low, l[i])
        if i - first_fill >= P["max_hold"]:
            close(1.0, c[i] * (1 + slip), taker)
            reason, exit_i = "time", i
            break
        i += 1
    if reason is None and first_fill is None:
        res["status"], res["reason"] = "waiting", ("掛單中，尚未成交" if P["variant"] == "A" else "已確認，掛單中尚未成交")
        res["filled_w"] = 0.0
        return res
    if reason is None:
        # 資料結束時仍持有：用最後收盤估值
        exit_i = n - 1
        unreal = E - Q * c[-1]
        res.update(status="open", reason="持倉中", pnl=float(pnl + unreal), avg=float(E / Q) if Q else None,
                   tp1_done=tp1_done, cur_stop=float(cur_stop if not tp1_done else min(cur_stop, trail_low * (1 + P["trail_pct"]))),
                   entry_ts=int(ts[first_fill]), exit_ts=int(ts[exit_i]), hold_h=int(exit_i - first_fill), mae=float(mae),
                   n_fills=len(res["fills"]))
    else:
        res.update(status="closed", reason=reason, pnl=float(pnl), entry_ts=int(ts[first_fill]),
                   exit_ts=int(ts[exit_i]), hold_h=int(exit_i - first_fill), mae=float(mae),
                   n_fills=len(res["fills"]), tp1_done=tp1_done)
    filled_w = sum(w[k] for k in range(len(lv)) if filled[k])
    res["filled_w"] = filled_w
    res["R"] = res["pnl"] / pl["plan_loss"] if pl["plan_loss"] > 0 else 0.0
    return res


def anatomy(A, ev, horizon=168):
    """拉盤的樣子：觸發後 7 天內最高到 Fib 幾倍、花幾小時、之後跌回多少。"""
    import numpy as np
    o, h, l, c, v, ts = A
    j = min(len(h), ev["i"] + horizon + 1)
    seg = h[ev["i"]:j]
    if len(seg) == 0:
        return None
    k = int(np.argmax(seg))
    span = ev["bh"] - ev["bl"]
    peak = seg[k]
    after = l[ev["i"] + k:j]
    return {"peak_ext": (peak - ev["bl"]) / span, "hours_to_peak": k,
            "peak_vs_box_top": peak / ev["bh"] - 1,
            "drop_from_peak": 1 - (after.min() / peak) if len(after) else 0.0,
            "end_vs_peak": c[j - 1] / peak - 1}
