# -*- coding: utf-8 -*-
"""
外資選擇權淨部位 + 加權指數 K 線圖（每日自動更新）

資料來源
  - 加權指數日 K：證交所  https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST
  - 外資 TXO 未平倉：期交所 三大法人-選擇權買賣權分計-依日期（CSV 下載）
                     https://www.taifex.com.tw/cht/3/callsAndPutsDateDown

淨部位定義（可在下面 UNIT 切換）
  CALL 淨額 = 外資買權「未平倉買賣淨額」
  PUT  淨額 = 外資賣權「未平倉買賣淨額」
  外資選擇權淨部位 = CALL 淨額 − PUT 淨額   （> 0 偏多，< 0 偏空）

用法
  python taiex_fini_chart.py              # 抓到今天並畫圖（第一次會補抓 START_DATE 起的歷史）
  python taiex_fini_chart.py --days 250   # 圖上只畫最近 250 個交易日
  python taiex_fini_chart.py --no-fetch   # 只用已存的資料重畫
"""
import argparse
import io
import os
import sys
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

# ───────────── 設定 ─────────────
START_DATE = date(2026, 1, 1)       # 第一次執行要補抓的起始日
UNIT = "amount"                      # "amount" = 契約金額(百萬元)；"lots" = 口數
DEFAULT_DAYS = 230                   # 圖上顯示的交易日數
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
OUT_DIR = os.path.join(BASE_DIR, "output")
TAIEX_CSV = os.path.join(DATA_DIR, "taiex.csv")
FINI_CSV = os.path.join(DATA_DIR, "fini_txo.csv")
FUT_CSV = os.path.join(DATA_DIR, "fini_fut.csv")
# 外資期貨未平倉：欄位名, 期交所代號, 顯示名稱
FUTURES = [("txf", "TXF", "台指期"), ("mxf", "MXF", "小台"), ("tmf", "TMF", "微台")]

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}


def to_num(s):
    if s is None:
        return float("nan")
    s = str(s).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return float("nan")


def month_starts(start, end):
    d = date(start.year, start.month, 1)
    while d <= end:
        yield d
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)


# ───────────── 加權指數（證交所） ─────────────
def fetch_taiex_month(d):
    url = "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST"
    r = requests.get(url, params={"date": d.strftime("%Y%m%d"), "response": "json"},
                     headers=HEADERS, timeout=20)
    r.raise_for_status()
    j = r.json()
    rows = []
    for row in j.get("data") or []:
        y, m, dd = row[0].strip().split("/")
        rows.append({
            "date": date(int(y) + 1911, int(m), int(dd)).isoformat(),
            "open": to_num(row[1]), "high": to_num(row[2]),
            "low": to_num(row[3]), "close": to_num(row[4]),
        })
    return rows


# ───────────── 外資 TXO 未平倉（期交所） ─────────────
def _col(df, *keys):
    """用關鍵字找欄位，避免期交所欄名有些微差異。"""
    for c in df.columns:
        if all(k in c for k in keys):
            return c
    raise KeyError(f"找不到欄位 {keys}，目前欄位：{list(df.columns)}")


def fetch_fini_range(start, end):
    url = "https://www.taifex.com.tw/cht/3/callsAndPutsDateDown"
    form = {"queryStartDate": start.strftime("%Y/%m/%d"),
            "queryEndDate": end.strftime("%Y/%m/%d"),
            "commodityId": "TXO"}
    r = requests.post(url, data=form, headers=HEADERS, timeout=30)
    r.raise_for_status()
    text = r.content.decode("cp950", errors="replace")
    if "日期" not in text.splitlines()[0]:
        return []                     # 該區間無資料（期交所會回 HTML 訊息頁）
    df = pd.read_csv(io.StringIO(text), index_col=False)
    df.columns = [c.strip() for c in df.columns]
    c_date, c_cp, c_who = _col(df, "日期"), _col(df, "買賣權"), _col(df, "身份別")
    c_lots = _col(df, "未平倉口數", "淨額")
    c_amt = _col(df, "未平倉契約金額", "淨額")
    df = df[df[c_who].astype(str).str.contains("外資")]
    out = {}
    for _, r_ in df.iterrows():
        dt = pd.to_datetime(str(r_[c_date]).strip()).date().isoformat()
        cp = str(r_[c_cp]).strip().upper()
        side = "call" if ("買權" in cp or "CALL" in cp) else "put"
        rec = out.setdefault(dt, {"date": dt})
        rec[f"{side}_lots"] = to_num(r_[c_lots])
        rec[f"{side}_amt"] = to_num(r_[c_amt]) / 1000.0   # 千元 → 百萬元
    return list(out.values())


def fetch_fut_range(start, end):
    """外資 台指期／小台／微台 多空未平倉口數淨額"""
    url = "https://www.taifex.com.tw/cht/3/futContractsDateDown"
    out = {}
    for col, cid, _ in FUTURES:
        form = {"queryStartDate": start.strftime("%Y/%m/%d"),
                "queryEndDate": end.strftime("%Y/%m/%d"),
                "commodityId": cid}
        r = requests.post(url, data=form, headers=HEADERS, timeout=30)
        r.raise_for_status()
        text = r.content.decode("cp950", errors="replace")
        if "日期" not in text.splitlines()[0]:
            continue
        df = pd.read_csv(io.StringIO(text), index_col=False)
        df.columns = [c.strip() for c in df.columns]
        c_date, c_who = _col(df, "日期"), _col(df, "身份別")
        c_oi = _col(df, "未平倉口數", "淨額")
        df = df[df[c_who].astype(str).str.contains("外資")]
        for _, r_ in df.iterrows():
            dt = pd.to_datetime(str(r_[c_date]).strip()).date().isoformat()
            out.setdefault(dt, {"date": dt})[col] = to_num(r_[c_oi])
        time.sleep(1)
    return list(out.values())


# ───────────── 增量更新 ─────────────
def load(path):
    return pd.read_csv(path, dtype={"date": str}) if os.path.exists(path) else pd.DataFrame()


def update(path, fetch_fn, label):
    old = load(path)
    today = date.today()
    if old.empty:
        start = START_DATE
    else:
        # 從最後一筆所在月份重抓（確保當月資料完整）
        start = datetime.strptime(old["date"].max(), "%Y-%m-%d").date().replace(day=1)
    new_rows = []
    for ms in month_starts(start, today):
        me = min(date(ms.year + (ms.month == 12), ms.month % 12 + 1, 1) - timedelta(days=1), today)
        try:
            rows = fetch_fn(ms, me)
            new_rows += rows
            print(f"  {label} {ms:%Y-%m}: {len(rows)} 筆")
        except Exception as e:
            print(f"  {label} {ms:%Y-%m}: 抓取失敗 → {e}", file=sys.stderr)
        time.sleep(3)                 # 證交所有頻率限制，別抓太快
    if new_rows:
        df = pd.concat([old, pd.DataFrame(new_rows)], ignore_index=True)
        df = df.drop_duplicates("date", keep="last").sort_values("date")
        os.makedirs(DATA_DIR, exist_ok=True)
        df.to_csv(path, index=False, encoding="utf-8-sig")
        return df
    return old


# ───────────── 畫圖 ─────────────
def build_frame(days):
    tx = load(TAIEX_CSV)
    fi = load(FINI_CSV)
    if tx.empty or fi.empty:
        sys.exit("沒有資料可畫，請先執行一次抓取。")
    miss = [c for c in ("call_amt", "put_amt", "call_lots", "put_lots") if c not in fi.columns]
    if miss:
        sys.exit(f"外資資料缺少欄位 {miss}；目前欄位：{list(fi.columns)}")
    df = tx.merge(fi, on="date", how="inner").sort_values("date").tail(days).reset_index(drop=True)
    k = "amt" if UNIT == "amount" else "lots"
    df["call"] = df[f"call_{k}"]
    df["put"] = df[f"put_{k}"]
    df["net"] = df["call"] - df["put"]
    fu = load(FUT_CSV)
    if fu.empty:
        fu = pd.DataFrame({"date": df["date"]})
    df = df.merge(fu, on="date", how="left")
    for col, _, _ in FUTURES:
        if col not in df.columns:
            df[col] = float("nan")
    df["dt"] = pd.to_datetime(df["date"])
    return df


def draw_png(df, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    plt.rcParams["font.sans-serif"] = ["Microsoft JhengHei", "PingFang TC", "Heiti TC",
                                       "Noto Sans CJK TC", "Noto Sans TC", "Arial Unicode MS",
                                       "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    unit = "百萬元" if UNIT == "amount" else "口"
    x = list(range(len(df)))
    fmt = FuncFormatter(lambda v, _: f"{v:,.0f}")

    fig = plt.figure(figsize=(14, 13), facecolor="white")
    gs = fig.add_gridspec(5, 1, height_ratios=[2.4, 1, 0.75, 0.75, 0.75], hspace=0.14)
    ax = fig.add_subplot(gs[0])          # 左軸：淨部位柱狀
    axk = ax.twinx()                     # 右軸：加權指數 K 線
    ax2 = fig.add_subplot(gs[1], sharex=ax)
    fut_axes = [fig.add_subplot(gs[2 + i], sharex=ax) for i in range(len(FUTURES))]

    fig.suptitle("外資選擇權淨部位  vs  加權指數", fontsize=20, fontweight="bold",
                 color="white", backgroundcolor="#123a8c", y=0.975)

    # 柱狀：淨部位（>0 金色，<0 黑色，同原圖）
    colors = ["#c8a45a" if v >= 0 else "#111111" for v in df["net"]]
    ax.bar(x, df["net"], width=0.7, color=colors, zorder=2)
    ax.axhline(0, color="#555", lw=0.8, zorder=1)
    lim = max(abs(df["net"]).max(), 1)
    ax.set_ylim(-lim * 4, lim * 4)       # 讓柱狀壓在下半部、K 線在上半部
    ax.yaxis.set_major_formatter(fmt)
    ax.set_ylabel(f"外資淨部位（{unit}）")
    ax.grid(axis="y", color="#ddd", lw=0.6)

    # K 線：漲紅跌黑
    for i, r in df.iterrows():
        c = "#e02020" if r["close"] >= r["open"] else "#111111"
        axk.vlines(i, r["low"], r["high"], color=c, lw=0.8, zorder=3)
        h = abs(r["close"] - r["open"]) or (r["high"] - r["low"]) * 0.02 or 1
        axk.bar(i, h, bottom=min(r["open"], r["close"]), width=0.6, color=c, zorder=4)
    lo, hi = df["low"].min(), df["high"].max()
    span = hi - lo
    axk.set_ylim(lo - span * 1.3, hi + span * 0.08)
    axk.yaxis.set_major_formatter(fmt)
    axk.yaxis.set_major_locator(MaxNLocator(14))
    axk.set_ylabel("加權指數")

    last = df.iloc[-1]
    ax.text(0.0, 1.015,
            f"{last['date']}   加權 {last['close']:,.0f}   外資淨部位 {last['net']:+,.0f} {unit}"
            f"   (CALL {last['call']:+,.0f} / PUT {last['put']:+,.0f})",
            transform=ax.transAxes, va="bottom", fontsize=10.5,
            bbox=dict(fc="white", ec="#999", alpha=0.9))

    # 下圖：CALL / PUT 淨未平倉
    ax2.plot(x, df["call"], color="#e02020", lw=1.6, label="CALL")
    ax2.plot(x, df["put"], color="#1a9a3a", lw=1.6, label="PUT")
    ax2.axhline(0, color="#555", lw=0.8)
    ax2.yaxis.set_major_formatter(fmt)
    ax2.set_ylabel(unit)
    ax2.grid(axis="y", color="#ddd", lw=0.6)
    ax2.legend(loc="upper center", ncol=2, frameon=False, fontsize=12)

    # 外資期貨未平倉淨口數：台指期／小台／微台（多=金、空=黑）
    for fax, (col, _, name) in zip(fut_axes, FUTURES):
        vals = df[col]
        fax.bar(x, vals.fillna(0), width=0.7,
                color=["#c8a45a" if v >= 0 else "#111111" for v in vals.fillna(0)])
        fax.axhline(0, color="#555", lw=0.8)
        fax.yaxis.set_major_formatter(fmt)
        fax.yaxis.set_major_locator(MaxNLocator(4))
        fax.grid(axis="y", color="#ddd", lw=0.6)
        lv = vals.dropna()
        txt = f"外資{name}未平倉淨口數" + (f"   {lv.iloc[-1]:+,.0f} 口" if len(lv) else "")
        fax.text(0.005, 0.95, txt, transform=fax.transAxes, va="top", fontsize=10.5,
                 bbox=dict(fc="white", ec="none", alpha=0.85))

    step = max(len(df) // 12, 1)
    ticks = x[::step]
    last_ax = fut_axes[-1]
    last_ax.set_xticks(ticks)
    last_ax.set_xticklabels([f"{d.month}/{d.day}" for d in df["dt"].iloc[ticks]])
    for a_ in [ax, ax2] + fut_axes[:-1]:
        plt.setp(a_.get_xticklabels(), visible=False)
    ax.set_xlim(-1, len(df))

    fig.text(0.99, 0.005, "資料：證交所、期交所三大法人（外資 TXO 未平倉淨額；外資期貨多空未平倉口數淨額）",
             ha="right", fontsize=8, color="#777")
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def draw_html(df, path):
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError:
        return False
    unit = "百萬元" if UNIT == "amount" else "口"
    fig = make_subplots(rows=5, cols=1, shared_xaxes=True,
                        row_heights=[0.42, 0.18, 0.13, 0.13, 0.13], vertical_spacing=0.025,
                        specs=[[{"secondary_y": True}], [{}], [{}], [{}], [{}]])
    for i, (col, _, name) in enumerate(FUTURES):
        fig.add_bar(x=df["date"], y=df[col], name=f"外資{name}未平倉(口)",
                    marker_color=["#c8a45a" if v >= 0 else "#111" for v in df[col].fillna(0)],
                    row=3 + i, col=1)
        fig.update_yaxes(title_text=name, row=3 + i, col=1)
    fig.add_bar(x=df["date"], y=df["net"], name=f"外資淨部位({unit})",
                marker_color=["#c8a45a" if v >= 0 else "#111" for v in df["net"]],
                row=1, col=1, secondary_y=False)
    fig.add_candlestick(x=df["date"], open=df["open"], high=df["high"], low=df["low"],
                        close=df["close"], name="加權指數",
                        increasing_line_color="#e02020", increasing_fillcolor="#e02020",
                        decreasing_line_color="#111", decreasing_fillcolor="#111",
                        row=1, col=1, secondary_y=True)
    fig.add_scatter(x=df["date"], y=df["call"], name="CALL", line_color="#e02020", row=2, col=1)
    fig.add_scatter(x=df["date"], y=df["put"], name="PUT", line_color="#1a9a3a", row=2, col=1)
    lim = max(abs(df["net"]).max(), 1)
    lo, hi = df["low"].min(), df["high"].max()
    fig.update_yaxes(range=[-lim * 4, lim * 4], title_text=f"外資淨部位({unit})",
                     row=1, col=1, secondary_y=False)
    fig.update_yaxes(range=[lo - (hi - lo) * 1.3, hi + (hi - lo) * 0.08], title_text="加權指數",
                     row=1, col=1, secondary_y=True)
    fig.update_xaxes(type="category", nticks=14, rangeslider_visible=False)
    fig.update_layout(title="外資選擇權淨部位 vs 加權指數", template="plotly_white",
                      height=1250, hovermode="x unified", bargap=0.2,
                      legend=dict(orientation="h", y=1.04))
    fig.write_html(path, include_plotlyjs="cdn")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ap.add_argument("--no-fetch", action="store_true")
    a = ap.parse_args()

    if not a.no_fetch:
        print("更新加權指數…")
        update(TAIEX_CSV, lambda s, e: fetch_taiex_month(s), "TAIEX")
        print("更新外資 TXO 未平倉…")
        update(FINI_CSV, fetch_fini_range, "外資TXO")
        print("更新外資期貨未平倉（台指／小台／微台）…")
        update(FUT_CSV, fetch_fut_range, "外資期貨")

    df = build_frame(a.days)
    os.makedirs(OUT_DIR, exist_ok=True)
    png = os.path.join(OUT_DIR, "chart.png")
    html = os.path.join(OUT_DIR, "chart.html")
    draw_png(df, png)
    print("已輸出", png)
    if draw_html(df, html):
        print("已輸出", html)


if __name__ == "__main__":
    main()
