"""Compare the independent backtest (A_*) with the engine outputs. Holdout filtered on load."""

import pandas as pd

ROOT = "D:/workspace/claude/quant"
RUN = ROOT + "/runs/study_20261121_213954"
OUT = ROOT + "/review"
END = pd.Timestamp("2023-12-29")
START = pd.Timestamp("2014-01-02")

pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 400)


def main():
    e = pd.read_csv(RUN + "/nav_research_period.csv", encoding="utf-8-sig")
    e.columns = ["date", "nav_e"]
    e["date"] = pd.to_datetime(e["date"])
    e = e[e["date"] <= END]
    a = pd.read_csv(OUT + "/A_nav.csv")
    a["date"] = pd.to_datetime(a["date"])
    a = a[a["date"] <= END]
    print("engine nav rows", len(e), "first", e["date"].min().date(), "last", e["date"].max().date())
    print("engine rows before start:", e[e["date"] < START].to_dict("records"))
    m = a.merge(e, on="date", how="outer", indicator=True)
    print("merge:", m["_merge"].value_counts().to_dict())
    b = m[m["_merge"] == "both"].copy()
    b["diff"] = b["nav"] - b["nav_e"]
    print("days compared", len(b), "max abs diff", b["diff"].abs().max())
    bad = b[b["diff"].abs() > 1e-6]
    print("days with |diff|>1e-6:", len(bad))
    if len(bad):
        print("first:", bad.iloc[0][["date", "nav", "nav_e", "diff"]].to_dict())
        print(bad[["date", "nav", "nav_e", "diff"]].head(15).to_string())
    print("final nav mine", b["nav"].iloc[-1], "engine", b["nav_e"].iloc[-1])

    fe = pd.read_csv(RUN + "/fills_research_period.csv", encoding="utf-8-sig")
    fe["date"] = pd.to_datetime(fe["date"])
    fe = fe[fe["date"] <= END]
    fa = pd.read_csv(OUT + "/A_fills.csv")
    fa["date"] = pd.to_datetime(fa["date"])
    fa = fa[fa["date"] <= END]
    print("fills engine", len(fe), "mine", len(fa))
    key = ["date", "symbol", "side"]
    print("dup keys engine", fe.duplicated(key).sum(), "mine", fa.duplicated(key).sum())
    j = fa.merge(fe, on=key, how="outer", suffixes=("_a", "_e"), indicator=True)
    print("fill merge:", j["_merge"].value_counts().to_dict())
    only = j[j["_merge"] != "both"]
    if len(only):
        print("unmatched fills (left_only = mine only, right_only = engine only):")
        print(only[key + ["quantity_a", "price_a", "quantity_e", "price_e", "_merge"]].head(60).to_string())
    bo = j[j["_merge"] == "both"].copy()
    bo["dq"] = bo["quantity_a"] - bo["quantity_e"]
    bo["dp"] = bo["price_a"] - bo["price_e"]
    bo["da"] = bo["amount_a"] - bo["amount_e"]
    bo["dc"] = bo["commission_a"] - bo["commission_e"]
    print("matched", len(bo), "qty diffs", (bo["dq"] != 0).sum(), "price diffs>1e-9", (bo["dp"].abs() > 1e-9).sum(),
          "amount diffs>0.005", (bo["da"].abs() > 0.005).sum(), "commission diffs>0.005", (bo["dc"].abs() > 0.005).sum())
    d = bo[(bo["dq"] != 0) | (bo["dp"].abs() > 1e-9) | (bo["da"].abs() > 0.005) | (bo["dc"].abs() > 0.005)]
    if len(d):
        print(d[key + ["quantity_a", "quantity_e", "price_a", "price_e", "amount_a", "amount_e", "commission_a", "commission_e"]].head(60).to_string())
    print("engine stamp/transfer nonzero:", (fe["stamp_duty"] != 0).sum(), (fe["transfer_fee"] != 0).sum())
    print("engine source values:", fe["source"].value_counts().to_dict())
    j.to_csv(OUT + "/A_fill_diff.csv", index=False)

    # variant: cents rounded with Python float round(x, 2) instead of half-up
    a2 = pd.read_csv(OUT + "/A_nav_pyround.csv")
    a2["date"] = pd.to_datetime(a2["date"])
    a2 = a2[a2["date"] <= END]
    m2 = a2.merge(e, on="date")
    d2 = (m2["nav"] - m2["nav_e"]).abs()
    print("[pyround variant] days", len(m2), "max abs nav diff", d2.max(), "days >1e-6:", int((d2 > 1e-6).sum()))
    f2 = pd.read_csv(OUT + "/A_fills_pyround.csv")
    f2["date"] = pd.to_datetime(f2["date"])
    f2 = f2[f2["date"] <= END]
    j2 = f2.merge(fe, on=key, how="outer", suffixes=("_a", "_e"), indicator=True)
    print("[pyround variant] fill merge", j2["_merge"].value_counts().to_dict(),
          "qty diffs", int((j2["quantity_a"] != j2["quantity_e"]).sum()),
          "amount diffs", int(((j2["amount_a"] - j2["amount_e"]).abs() > 0.005).sum()),
          "commission diffs", int(((j2["commission_a"] - j2["commission_e"]).abs() > 0.005).sum()))


if __name__ == "__main__":
    main()
