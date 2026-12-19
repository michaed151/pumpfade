"""策略三：美股組合的「動能 70%」— 手機自動模擬盤（只用 Python 內建功能）。

規則與電腦回測相同（ls-ratio-us/us_momentum3.py 的 V7）：
- 標的：75 檔有上 Bybit 美股永續合約的大型股，價格用 Yahoo 實股日 K
- 每月最後一個交易日收盤，算 12-1 動能（21 個交易日前收盤 ÷ 252 個交易日前收盤 − 1）
- 依分數由高到低挑 10 檔，每個產業最多 2 檔；等權重（各 10%）、只做多、總曝險 1 倍
- 下個月第一個交易日開盤換股；成本：換手 × 0.105%，資金費率每天 0.009% × 曝險
- 這部分用總資金的 70%；另外 30% 由 turtle_paper.py（海龜）管理

由 run_loop.sh 每小時呼叫；美股收盤後（美東 16:30 後）有新的完整交易日才做事。不會下任何真實訂單。
"""
import os
import sys
import time
from datetime import datetime

import turtle_paper as T

D = os.path.join(T.ROOT, "mm")
SHARE = 0.70
FEE, FUND = 0.00055 + 0.0005, 0.00009
TOP, PER_SECTOR = 10, 2
SECT = {}
for _s, _n in {"半導體": "NVDA AVGO AMD INTC MU TSM QCOM ARM ASML AMAT KLAC LRCX TXN",
               "軟體": "MSFT ORCL ADBE CRM NOW PLTR SNOW NET CRWD PANW INTU SHOP",
               "網路媒體": "GOOGL META NFLX DIS SPOT RBLX UBER BKNG MELI AMZN DKNG",
               "硬體": "AAPL CSCO DELL ANET IBM",
               "金融加密": "COIN MSTR HOOD PYPL SOFI JPM BAC GS V MA AXP BX",
               "消費": "WMT COST KO PEP MCD NKE HD PG TSLA",
               "醫療": "LLY UNH JNJ PFE MRK ABBV ISRG TMO",
               "能源工業": "XOM BA GE LMT"}.items():
    for _t in _n.split():
        SECT[_t] = _s


def pick(data, day):
    """用 day（含）以前的收盤算分數，回傳 [(股票, 分數)]。"""
    sc = []
    for tk, rows in data.items():
        idx = next((k for k in range(len(rows) - 1, -1, -1) if rows[k][0] <= day), None)
        if idx is None or idx < 252 or rows[idx][0] != day:
            continue
        sc.append((rows[idx - 21][4] / rows[idx - 252][4] - 1, tk))
    sc.sort(reverse=True)
    cnt, out = {}, []
    for s, tk in sc:
        sec = SECT.get(tk, tk)
        if cnt.get(sec, 0) >= PER_SECTOR:
            continue
        cnt[sec] = cnt.get(sec, 0) + 1
        out.append((tk, s))
        if len(out) >= TOP:
            break
    return out


def bar(data, tk, day):
    return next((r for r in data.get(tk) or [] if r[0] == day), None)


def value(state, data, day, field):
    """部位市值：field 1＝開盤、4＝收盤；沒資料就用最後已知價格。"""
    v = 0.0
    for tk, h in state["hold"].items():
        b = bar(data, tk, day)
        if b:
            h["last"] = b[field]
        v += h["units"] * h["last"]
    return v


def step_day(state, day, prev, data, msgs):
    if state.get("force") or day[:7] != prev[:7]:
        picks = pick(data, prev)
        if len(picks) >= 5:
            V = state["cash"] + value(state, data, day, 1)
            target = {tk: V / TOP for tk, _ in picks}
            turnover, new = 0.0, {}
            for tk in set(target) | set(state["hold"]):
                cur = state["hold"].get(tk)
                b = bar(data, tk, day)
                px = b[1] if b else (cur["last"] if cur else None)
                cv = cur["units"] * px if cur else 0.0
                tv = target.get(tk, 0.0) if px else 0.0
                turnover += abs(tv - cv)
                if tv > 0:
                    new[tk] = {"units": tv / px, "entry": cur["entry"] if cur else px,
                               "since": cur["since"] if cur else day, "last": px}
            cost = turnover * FEE
            state["hold"] = new
            state["cash"] = V - cost - sum(h["units"] * h["last"] for h in new.values())
            state["force"] = False
            added = [tk for tk, _ in picks if tk not in state.get("prev_list", [])]
            removed = [tk for tk in state.get("prev_list", []) if tk not in target]
            state["prev_list"] = [tk for tk, _ in picks]
            with open(os.path.join(D, "rebalance.csv"), "a", encoding="utf-8") as fh:
                fh.write(f"{day},{V:.2f},{cost:.2f}," + " ".join(f"{tk}:{s:.2f}" for tk, s in picks) + "\n")
            msgs.append(f"換股（{day} 開盤）：\n  持有 " + "、".join(f"{tk}({T.bybit_symbol(tk)}) {s:+.0%}" for tk, s in picks) +
                        f"\n  新增 {'、'.join(added) or '無'}｜賣出 {'、'.join(removed) or '無'}｜換手成本 {cost:.2f} USDT")
    pos = value(state, data, day, 4)
    state["cash"] -= FUND * pos
    state["equity"] = state["cash"] + pos
    state["peak"] = max(state.get("peak", state["equity"]), state["equity"])
    state["last_day"] = day
    with open(os.path.join(D, "equity.csv"), "a", encoding="utf-8") as fh:
        fh.write(f"{day},{state['equity']:.2f}\n")


def main():
    os.makedirs(D, exist_ok=True)
    cfg = T.load(os.path.join(T.ROOT, "config.json"), {})
    sp = os.path.join(D, "state.json")
    state = T.load(sp, {})
    target = T.last_complete_day()
    if state.get("last_day") and state["last_day"] >= target and "--force" not in sys.argv:
        summary(state)
        T.save(sp, state)
        return
    errors, data = [], {}
    for tk in T.STOCKS:
        try:
            rows = [r for r in T.yahoo_daily(tk, "2y") if r[0] <= target]
            if rows:
                data[tk] = rows
        except T.ApiError as e:
            errors.append(str(e))
        time.sleep(0.2)
    days = sorted({r[0] for rows in data.values() for r in rows})
    if not days:
        errors.append("Yahoo 全部抓不到，下個小時再試")
    else:
        if "equity" not in state:
            eq = float(cfg.get("equity_usdt", 1000)) * SHARE
            state.update(equity=eq, start_equity=eq, cash=eq, hold={}, started=days[-1], last_day=days[-1],
                         force=True, peak=eq)
            T.telegram(f"【策略三 美股組合｜動能 70%】模擬盤啟動：資金 {eq:.0f} USDT。\n"
                       f"每月第一個交易日開盤換股（12-1 動能前 10 名、每產業最多 2 檔、等權重）。\n"
                       f"第一次建倉在下一個交易日開盤。")
        msgs = []
        new_days = [d for d in days if d > state["last_day"]]
        for day in new_days:
            if sum(1 for rows in data.values() if rows[-1][0] >= day) < len(data) * 0.5:
                continue
            prev = days[days.index(day) - 1]
            step_day(state, day, prev, data, msgs)
        if msgs:
            dd = 1 - state["equity"] / state["peak"]
            T.telegram(f"【策略三 美股組合｜動能 70%】\n" + "\n".join(msgs) +
                       f"\n動能資金 {state['equity']:.2f} USDT（{state['equity'] / state['start_equity'] - 1:+.1%}，"
                       f"距高點 −{dd:.1%}）")
    if errors:
        with open(os.path.join(D, "errors.log"), "a", encoding="utf-8") as fh:
            fh.write(f"--- {datetime.now(T.TW):%Y-%m-%d %H:%M}\n" + "\n".join(errors[:20]) + "\n")
    with open(os.path.join(D, "run.log"), "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(T.TW):%m-%d %H:%M} 交易日 {state.get('last_day')}、資金 {state.get('equity', 0):.2f}、"
                 f"持股 {len(state.get('hold', {}))}、錯誤 {len(errors)}\n")
    summary(state)
    T.save(sp, state)


def summary(state):
    if "equity" not in state:
        return
    today = datetime.now(T.TW).strftime("%Y-%m-%d")
    if datetime.now(T.TW).hour < 12 or state.get("summary_date") == today:
        return
    hold = "、".join(f"{tk} {h['last'] / h['entry'] - 1:+.1%}" for tk, h in state["hold"].items()) or "尚未建倉"
    dd = 1 - state["equity"] / state.get("peak", state["equity"])
    if T.telegram(f"【策略三 美股組合｜動能 70%】{today}\n資金 {state['equity']:.2f} USDT"
                  f"（{state['equity'] / state['start_equity'] - 1:+.1%}，自 {state['started']} 起，距高點 −{dd:.1%}）\n"
                  f"持股：{hold}"):
        state["summary_date"] = today


if __name__ == "__main__":
    main()
