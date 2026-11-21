"""Independent re-implementation of the ETF rotation backtest, written from the spec only.

Imports pandas/numpy only. Reads curated parquet files directly.
Every table is cut to date <= 2023-12-29 immediately after loading (holdout is sealed).

Outputs (all in review/):
  A_nav.csv, A_fills.csv      main run, cents rounded half-up (my reading of "rounded to cents")
  A_nav_pyround.csv           variant: cents rounded with Python float round(x, 2) (literal reading of
                              "amount = round(quantity x fill price, 2)")
  A_signals.csv, A_rejects.csv, A_coverage.csv   diagnostics
"""

import numpy as np
import pandas as pd

ROOT = "D:/workspace/claude/quant"
CURATED = ROOT + "/data/curated"
OUT = ROOT + "/review"

START = pd.Timestamp("2014-01-02")
END = pd.Timestamp("2023-12-29")  # holdout seal: nothing after this date is ever loaded

UNIVERSE = [
    "510300.SH",
    "510500.SH",
    "512100.SH",
    "159915.SZ",
    "588000.SH",
    "510880.SH",
    "513100.SH",
    "159920.SZ",
    "518880.SH",
    "511010.SH",
]
T0 = {"513100.SH", "159920.SZ", "518880.SH", "511010.SH"}

INITIAL_CASH = 20000.0
LOOKBACK = 20
TOP_K = 2
SLIPPAGE = 0.0005
COMM_RATE = 0.00025
COMM_MIN = 5.0
LOT = 100
VOL_CAP = 0.05
INVEST_FRAC = 0.99
BAND = 0.05
EPS = 1e-9


def half_up(x, n):
    """Round half-up to n decimals (float-safe via a tiny epsilon)."""
    m = 10.0**n
    return float(np.floor(x * m + 0.5 + 1e-7) / m)


def floor_lot(q):
    return int(np.floor(q / LOT + EPS)) * LOT


def limit_pct(sym, date):
    if sym == "588000.SH":
        return 0.20
    if sym == "159915.SZ":
        return 0.20 if date >= pd.Timestamp("2020-08-24") else 0.10
    return 0.10


def load_calendar():
    cal = pd.read_parquet(CURATED + "/trade_calendar.parquet")
    cal["date"] = pd.to_datetime(cal["date"])
    cal = cal[cal["date"] <= END]
    return list(cal["date"].sort_values().reset_index(drop=True))


def load_bars(sym):
    df = pd.read_parquet(CURATED + "/daily/" + sym + ".parquet")
    df["date"] = pd.to_datetime(df["date"])
    df = df[df["date"] <= END]
    df = df[df["status"] == "ok"]
    return df.sort_values("date").reset_index(drop=True)


def load_actions(sym):
    df = pd.read_parquet(CURATED + "/actions/" + sym + ".parquet")
    df["ex_date"] = pd.to_datetime(df["ex_date"])
    df = df[df["ex_date"] <= END]
    df = df[df["status"] == "ok"]
    return df.sort_values("ex_date").reset_index(drop=True)


def prepare(sym, bars, actions):
    """Per-bar table: reference prev close (ex-adjusted), limits, adjusted close, bar count."""
    acts = [(r.ex_date, float(r.cash_per_share), float(r.split_ratio)) for r in actions.itertuples()]
    dates = list(bars["date"])
    closes = list(bars["close"].astype(float))
    ref = []
    adj = []
    factor = 1.0
    for i, d in enumerate(dates):
        if i == 0:
            ref.append(np.nan)
            adj.append(closes[i] * factor)
            continue
        prev_d = dates[i - 1]
        r = closes[i - 1]
        for ex, cash, ratio in acts:
            if prev_d < ex <= d:
                factor *= ratio * r / (r - cash)
                r = (r - cash) / ratio
        ref.append(r)
        adj.append(closes[i] * factor)
    out = bars[["date", "open", "high", "low", "close", "volume"]].copy()
    out["ref"] = ref
    out["adj"] = adj
    out["nbar"] = np.arange(1, len(out) + 1)
    pcts = [limit_pct(sym, d) for d in dates]
    out["up"] = [half_up(r * (1 + p), 3) if r == r else np.inf for r, p in zip(ref, pcts)]
    out["down"] = [half_up(r * (1 - p), 3) if r == r else -np.inf for r, p in zip(ref, pcts)]
    return out.set_index("date")


def run(amount_mode):
    if amount_mode == "half_up":
        def r2(x):
            return half_up(x, 2)
    else:
        def r2(x):
            return round(x, 2)

    cal = load_calendar()
    cal_pos = {d: i for i, d in enumerate(cal)}
    days = [d for d in cal if START <= d <= END]

    bars = {}
    acts = {}
    adj_ff = {}
    for s in UNIVERSE:
        a = load_actions(s)
        acts[s] = [(r.ex_date, float(r.cash_per_share), float(r.split_ratio)) for r in a.itertuples()]
        b = prepare(s, load_bars(s), a)
        bars[s] = b
        adj_ff[s] = b["adj"].reindex(cal).ffill()

    cash = INITIAL_CASH
    shares = {}
    last_px = {}  # last available close, kept consistent with share count across splits
    pending = []
    fills = []
    nav_rows = []
    sig_rows = []
    rejects = []
    cov = []  # (date, symbol, event, detail) - which spec branches were actually exercised
    prev_day = None

    for d in days:
        # 1. everything held becomes sellable
        sellable = dict(shares)

        # 2. corporate actions
        for s in sorted(UNIVERSE):
            for ex, c, ratio in acts[s]:
                hit = (ex == d) if prev_day is None else (prev_day < ex <= d)
                if not hit:
                    continue
                if shares.get(s, 0) > 0:
                    if c != 0:
                        div = r2(shares[s] * c)
                        cash += div
                        cov.append((d, s, "dividend_received", f"shares={shares[s]} cps={c} cash={div}"))
                    if ratio != 1.0:
                        new = int(np.floor(shares[s] * ratio + EPS))
                        cov.append((d, s, "split_on_holding", f"{shares[s]}->{new} ratio={ratio}"))
                        shares[s] = new
                        sellable[s] = new
                    if s in last_px:
                        last_px[s] = (last_px[s] - c) / ratio
                if ratio != 1.0:
                    for o in pending:
                        if o["symbol"] == s:
                            cov.append((d, s, "split_on_pending_order", f"{o['side']} qty={o['qty']} close_all={o['close_all']}"))
                            if not o["close_all"]:
                                o["qty"] = int(np.floor(o["qty"] * ratio + EPS))

        # 3. execute pending orders: sells first, then buys, each in symbol order
        still = []
        for side in ("sell", "buy"):
            for o in sorted([x for x in pending if x["side"] == side], key=lambda x: x["symbol"]):
                s = o["symbol"]
                b = bars[s]
                if d not in b.index:
                    rejects.append((d, s, side, "no_bar"))
                    still.append(o)
                    continue
                row = b.loc[d]
                op = float(row["open"])
                up = float(row["up"])
                dn = float(row["down"])
                cap = floor_lot(VOL_CAP * float(row["volume"]))
                if side == "sell":
                    if op <= dn + EPS:
                        rejects.append((d, s, side, "limit_down"))
                        still.append(o)
                        continue
                    avail = sellable.get(s, 0)
                    want = avail if o["close_all"] else min(o["qty"], avail)
                    q = min(want, cap)
                    if q < want:
                        cov.append((d, s, "volume_cap_bound_sell", f"want={want} cap={cap}"))
                    if q <= 0:
                        if want > 0:
                            rejects.append((d, s, side, "vol_cap_zero"))
                            still.append(o)
                        continue
                    raw = op * (1 - SLIPPAGE)
                    px = min(max(raw, dn), up)
                    if px != raw:
                        cov.append((d, s, "sell_price_clamped", f"raw={raw} px={px}"))
                    amount = r2(q * px)
                    comm = r2(max(amount * COMM_RATE, COMM_MIN))
                    cash += amount - comm
                    shares[s] -= q
                    sellable[s] = sellable.get(s, 0) - q
                    if shares[s] == 0:
                        del shares[s]
                    if q % LOT != 0:
                        cov.append((d, s, "odd_lot_sell", f"q={q}"))
                    if not o["close_all"]:
                        cov.append((d, s, "partial_rebalance_sell", f"q={q}"))
                    fills.append((d, s, side, q, px, amount, comm, op))
                    if q < want:
                        rem = dict(o)
                        if not o["close_all"]:
                            rem["qty"] = o["qty"] - q
                        still.append(rem)
                else:
                    if op >= up - EPS:
                        rejects.append((d, s, side, "limit_up"))
                        still.append(o)
                        continue
                    want = floor_lot(o["qty"])
                    q = min(want, cap)
                    capped = want - q
                    if capped > 0:
                        cov.append((d, s, "volume_cap_bound_buy", f"want={want} cap={cap}"))
                    raw = op * (1 + SLIPPAGE)
                    px = min(max(raw, dn), up)
                    if px != raw:
                        cov.append((d, s, "buy_price_clamped", f"raw={raw} px={px}"))
                    q0 = q
                    amount = 0.0
                    comm = 0.0
                    while q > 0:
                        amount = r2(q * px)
                        comm = r2(max(amount * COMM_RATE, COMM_MIN))
                        if amount + comm <= cash + EPS:
                            break
                        q -= LOT
                    if q < q0:
                        cov.append((d, s, "buy_reduced_for_cash", f"ordered={q0} filled={q} cash={cash:.2f} px={px:.6f}"))
                    if q > 0:
                        cash -= amount + comm
                        shares[s] = shares.get(s, 0) + q
                        if s in T0:
                            sellable[s] = sellable.get(s, 0) + q
                        if o.get("add"):
                            cov.append((d, s, "partial_rebalance_buy", f"q={q}"))
                        fills.append((d, s, side, q, px, amount, comm, op))
                    else:
                        rejects.append((d, s, side, "no_cash_or_cap"))
                    if capped > 0:
                        rem = dict(o)
                        rem["qty"] = capped
                        still.append(rem)
        pending = still

        # 5. mark to market
        close_today = {}
        for s in UNIVERSE:
            if d in bars[s].index:
                close_today[s] = float(bars[s].at[d, "close"])
                last_px[s] = close_today[s]
            elif s in shares:
                cov.append((d, s, "mtm_with_stale_close", f"px={last_px[s]}"))
        equity = cash + sum(q * last_px[s] for s, q in shares.items())
        nav_rows.append((d, equity / INITIAL_CASH, cash, equity, ";".join(f"{s}:{q}" for s, q in sorted(shares.items()))))

        # 6. signal on last trading day of the Mon-Sun calendar week
        i = cal_pos[d]
        if i + 1 < len(cal):
            nxt = cal[i + 1]
            monday = d - pd.Timedelta(days=d.weekday())
            is_signal = nxt >= monday + pd.Timedelta(days=7)
        else:
            is_signal = d.weekday() == 4
        if is_signal:
            past = cal[i - LOOKBACK]
            mom = {}
            for s in UNIVERSE:
                b = bars[s]
                if d not in b.index or int(b.at[d, "nbar"]) < LOOKBACK + 1:
                    continue
                p0 = adj_ff[s].get(past, np.nan)
                if p0 != p0:
                    continue
                mom[s] = float(b.at[d, "adj"]) / float(p0) - 1.0
            ranked = sorted([(s, m) for s, m in mom.items() if m > 0], key=lambda x: (-x[1], x[0]))
            picks = [s for s, _ in ranked[:TOP_K]]
            sig_rows.append((d, ";".join(picks), ";".join(f"{s}:{mom[s]:.6f}" for s in sorted(mom, key=lambda k: (-mom[k], k)))))
            if len(pending):
                cov.append((d, "", "pending_replaced_by_new_signal", str(len(pending))))

            # 7. targets -> orders (replace everything still pending)
            w = 1.0 / TOP_K
            investable = equity * INVEST_FRAC
            pending = []
            for s in sorted(set(shares) | set(picks)):
                held = shares.get(s, 0)
                if s not in picks:
                    if held > 0:
                        pending.append({"symbol": s, "side": "sell", "qty": held, "close_all": True})
                    continue
                c = close_today[s]
                if held > 0 and abs(held * c / equity - w) < BAND:
                    continue
                tgt = floor_lot(investable * w / c)
                diff = tgt - held
                if held > 0:
                    cov.append((d, s, "band_breached_on_held", f"weight={held * c / equity:.4f} tgt={tgt} held={held}"))
                if tgt == 0:
                    cov.append((d, s, "target_below_one_lot", f"close={c} budget={investable * w:.2f}"))
                if diff > 0:
                    if floor_lot(diff) > 0:
                        pending.append({"symbol": s, "side": "buy", "qty": floor_lot(diff), "close_all": False, "add": held > 0})
                elif diff < 0:
                    q = floor_lot(-diff)
                    if q > 0:
                        pending.append({"symbol": s, "side": "sell", "qty": q, "close_all": False})
        prev_day = d

    nav = pd.DataFrame(nav_rows, columns=["date", "nav", "cash", "equity", "positions"])
    assert nav["date"].max() <= END
    f = pd.DataFrame(fills, columns=["date", "symbol", "side", "quantity", "price", "amount", "commission", "open_price"])
    sg = pd.DataFrame(sig_rows, columns=["date", "picks", "momentum"])
    rj = pd.DataFrame(rejects, columns=["date", "symbol", "side", "reason"])
    cv = pd.DataFrame(cov, columns=["date", "symbol", "event", "detail"])
    for t in (nav, f, sg, rj, cv):
        if len(t):
            t["date"] = pd.to_datetime(t["date"]).dt.strftime("%Y-%m-%d")
    return nav, f, sg, rj, cv


def main():
    nav, f, sg, rj, cv = run("half_up")
    nav.to_csv(OUT + "/A_nav.csv", index=False)
    f.to_csv(OUT + "/A_fills.csv", index=False)
    sg.to_csv(OUT + "/A_signals.csv", index=False)
    rj.to_csv(OUT + "/A_rejects.csv", index=False)
    cv.to_csv(OUT + "/A_coverage.csv", index=False)
    print("half_up : days", len(nav), "fills", len(f), "signals", len(sg), "rejects", len(rj))
    print("half_up : final nav", nav["nav"].iloc[-1], "on", nav["date"].iloc[-1])
    print(cv["event"].value_counts().to_string())

    nav2, f2, _, _, _ = run("pyround")
    nav2.to_csv(OUT + "/A_nav_pyround.csv", index=False)
    f2.to_csv(OUT + "/A_fills_pyround.csv", index=False)
    print("pyround : final nav", nav2["nav"].iloc[-1], "fills", len(f2))


if __name__ == "__main__":
    main()
