#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美股指数投资决策助手 — 实时数据同步与极值预警脚本 (V2.2 核验增强版)
1. 抓取 Yahoo Finance 美股核心指数、200日均线、QDII 场内 ETF 与汇率数据
2. 优先实时获取 CNN 恐惧与贪婪指数，并结合 FactSet / Yardeni / Shiller / FRED 权威估值基准
3. 运行 2005 年至今真实日线回测引擎（含 6 个月 / 1 年期收益率分布与最大回撤）
4. 导出严格合规的 market_data.json 并支持飞书 / 钉钉 / 企业微信 / Telegram Webhook 极值推送
"""

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from etf_freshness import resolve_etf_quote, validate_etf_snapshot
from market_sessions import CORE_KEYS, completed_session, decisions_ready, require_expected_session

import numpy as np
import pandas as pd
import requests
import yfinance as yf

WORKSPACE_DIR = os.path.dirname(os.path.abspath(__file__))
ARTIFACT_DIR = os.environ.get("DASHBOARD_ARTIFACT_DIR", "").strip()

# 权威机构交叉核验基准（在外部估值无免费实时 API 或反爬/网络异常时作为核验基准/回退）
VERIFIED_DATE = "2026-12-04"
VERIFIED_DATES = {
    "forwardPE_sp500": "2026-12-04",
    "forwardPE_nasdaq": "2026-12-04",
    "cape": "2026-12-04",
    "buffett": "2026-12-04",
    "bondYield10y": "2026-12-21",
    "yieldCurve": "2026-12-22",
    "pmi": "2026-11",
}
VERIFIED_BENCHMARKS = {
    # CNN Business Fear & Greed Index (2026-12-04 核验: 47, Neutral 中性)
    "fearGreed": 47,
    # FactSet Earnings Insight (2026-12-04 报告: Forward 12M P/E = 17.1x; 5年均值 19.8x, 10年均值 19.1x)
    "forwardPE_sp500": 17.1,
    # MacroMicro / Yardeni Research (2026-12-04 核验: Nasdaq 100 Forward P/E ≈ 24.16x)
    "forwardPE_nasdaq": 24.2,
    # Robert Shiller / Multpl / GuruFocus (2026-12-04 日度实时估值 ≈ 38.3-38.8)
    "cape": 38.5,
    # FRED / MacroMicro Wilshire 5000 / US Nominal GDP (2026-12-04 核验: ≈ 223.8%)
    "buffett": 224,
    # FRED DGS10 10年期美债收益率 (2026-12-21 核验: 5.02%)
    "bondYield10y": 5.02,
    # FRED T10Y2Y 10年期与2年期美债利差 (2026-12-22 核验: +0.17%)
    "yieldCurve": 0.17,
    # ISM 制造业 PMI (2026-11 核验: 55.4)
    "pmi": 55.4,
}

# 市场价格最后防线回退值（仅在网络异常且本地无旧快照时兜底）
STATIC_PRICE_FALLBACKS = {
    "sp500": 7401.3,
    "sp500_200ma": 7362.5,
    "nasdaq": 27367.6,
    "nasdaq_200ma": 26500.0,
    "vix": 18.38,
    "vix_50ma": 19.0,
    "usdcny": 6.6605,
    "513500": 2.581,
    "513100": 2.174,
    "159941": 1.605,
}

# 极值预警触发阈值（与前端「🔔 极值预警」模块保持一致）
ALERT_THRESHOLDS = {
    "extreme_fear_score": 25,
    "extreme_vix": 30.0,
    "extreme_greed_score": 75,
    "ma200_breakdown_pct": -8.0,
}


def configure_console_utf8():
    """确保 Windows GBK 控制台下打印中文与 Emoji 不抛出 UnicodeEncodeError"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def round_half_up(val):
    """与前端 JS Math.round 保持完全一致的四舍五入（正数半入）"""
    return int(math.floor(float(val) + 0.5))


def classify_fear_greed(score):
    """根据 CNN 官方区间返回 (中文标签, 英文标签)"""
    s = max(0, min(100, int(round_half_up(score))))
    if s <= 25:
        return "极度恐慌", "Extreme Fear"
    if s <= 45:
        return "恐慌", "Fear"
    if s <= 55:
        return "中性", "Neutral"
    if s <= 75:
        return "贪婪", "Greed"
    return "极度贪婪", "Extreme Greed"


def describe_nasdaq_pe(pe_ndx):
    """根据纳指100前瞻 P/E 返回动态估值状态描述"""
    if pe_ndx < 19.0:
        return "科技估值处于历史深度低估区间"
    if pe_ndx < 22.0:
        return "科技估值已显著消化，性价比突出"
    if pe_ndx <= 25.5:
        return "接近历史长期均值区间"
    return "科技估值偏高，需警惕回撤风险"


def load_previous_market():
    """读取本地旧 market_data.json，在单个 Ticker 临时抓取失败时用作优先回退"""
    local_path = os.path.join(WORKSPACE_DIR, "market_data.json")
    try:
        if os.path.exists(local_path):
            with open(local_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if isinstance(payload, dict) and isinstance(payload.get("market"), dict):
                return payload["market"]
    except Exception:
        pass
    return {}


def _extract_close_frame(raw_df, tickers):
    """兼容不同版本 yfinance 的列结构，稳定提取收盘价 DataFrame"""
    if raw_df is None or len(raw_df) == 0:
        return pd.DataFrame()
    if isinstance(raw_df.columns, pd.MultiIndex):
        level0 = raw_df.columns.get_level_values(0)
        if "Close" in level0:
            return raw_df["Close"]
        if "Adj Close" in level0:
            return raw_df["Adj Close"]
        return raw_df
    if "Close" in raw_df.columns and len(tickers) == 1:
        return pd.DataFrame({tickers[0]: raw_df["Close"]})
    return raw_df


def _safe_series(df, ticker):
    """从收盘价 DataFrame 中安全提取有限浮点序列"""
    if df is None or df.empty or ticker not in df.columns:
        return pd.Series(dtype=float)
    series = pd.to_numeric(df[ticker], errors="coerce")
    series = series.replace([np.inf, -np.inf], np.nan).dropna()
    return series


def get_verified_fear_greed():
    """
    获取并核验 CNN Fear & Greed 指数。
    返回: (score: int, source_desc: str)
    """
    browser_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://edition.cnn.com/markets/fear-and-greed",
        "Origin": "https://edition.cnn.com",
    }

    # 1. 尝试 CNN 官方 dataviz JSON 接口
    try:
        resp = requests.get(
            "https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
            headers=browser_headers,
            timeout=6,
        )
        if resp.status_code == 200:
            body = resp.json()
            fg_obj = body.get("fear_and_greed") if isinstance(body, dict) else None
            val = fg_obj.get("score") if isinstance(fg_obj, dict) else None
            if val is not None:
                score = max(0, min(100, round_half_up(float(val))))
                return score, "CNN Business 恐惧与贪婪指数 (官方实时 API)"
    except Exception:
        pass

    # 2. 尝试公开镜像源
    try:
        resp = requests.get(
            "https://feargreedmeter.com/api/fear-and-greed",
            headers={"User-Agent": browser_headers["User-Agent"]},
            timeout=5,
        )
        if resp.status_code == 200:
            body = resp.json()
            if isinstance(body, dict):
                val = body.get("score")
                if val is None:
                    val = body.get("fgi")
                if val is not None:
                    score = max(0, min(100, round_half_up(float(val))))
                    return score, "CNN Business 恐惧与贪婪指数 (实时镜像 API)"
    except Exception:
        pass

    # 3. 回退到最新人工联网核验基准
    return (
        VERIFIED_BENCHMARKS["fearGreed"],
        f"CNN Business 恐惧与贪婪指数 ({VERIFIED_DATE} 核验基准)",
    )


def compute_real_backtest(cur_vix, cur_ma_dev, prev_backtest=None):
    """基于 2005 年至今真实日线计算相似市场状态下的 6 个月 / 1 年期真实回测分布"""
    print("[1.5/4] 正在运行 2005-2026 真实日线历史回测引擎...")
    bt_tickers = ["^GSPC", "^NDX", "^VIX"]
    try:
        raw = yf.download(bt_tickers, start="2005-01-01", progress=False, auto_adjust=False)
        hist = _extract_close_frame(raw, bt_tickers)
    except Exception as exc:
        print(f"  ⚠️ 历史日线抓取失败: {exc}")
        hist = pd.DataFrame()

    required_cols = [c for c in bt_tickers if c in hist.columns]
    if len(required_cols) < 3:
        if isinstance(prev_backtest, dict) and prev_backtest.get("sp500"):
            print("  ⚠️ 回测数据源不完整，已沿用本地最近一次有效回测结果。")
            return prev_backtest
        raise RuntimeError("回测所需行情序列 (^GSPC, ^NDX, ^VIX) 下载失败且无本地缓存")

    hist = hist[bt_tickers].apply(pd.to_numeric, errors="coerce").dropna().copy()
    if len(hist) < 500:
        if isinstance(prev_backtest, dict) and prev_backtest.get("sp500"):
            print("  ⚠️ 历史日线样本不足，已沿用本地最近一次有效回测结果。")
            return prev_backtest
        raise RuntimeError(f"历史日线样本不足 ({len(hist)} 条)，无法运行回测")

    hist["sp_ma200"] = hist["^GSPC"].rolling(window=200).mean()
    hist["ma_dev"] = ((hist["^GSPC"] - hist["sp_ma200"]) / hist["sp_ma200"]) * 100.0
    hist["sp_6m"] = (hist["^GSPC"].shift(-126) / hist["^GSPC"] - 1.0) * 100.0
    hist["sp_1y"] = (hist["^GSPC"].shift(-252) / hist["^GSPC"] - 1.0) * 100.0
    hist["ndx_6m"] = (hist["^NDX"].shift(-126) / hist["^NDX"] - 1.0) * 100.0
    hist["ndx_1y"] = (hist["^NDX"].shift(-252) / hist["^NDX"] - 1.0) * 100.0

    # 分别计算向后 6 个月 (126 交易日) 与 1 年 (252 交易日) 内相对买入日收盘的最大回撤
    sp_arr = hist["^GSPC"].values
    ndx_arr = hist["^NDX"].values
    n_total = len(hist)
    sp_dd_6m = np.full(n_total, np.nan)
    sp_dd_1y = np.full(n_total, np.nan)
    ndx_dd_6m = np.full(n_total, np.nan)
    ndx_dd_1y = np.full(n_total, np.nan)

    for i in range(n_total - 126):
        sp_dd_6m[i] = (np.min(sp_arr[i + 1 : i + 127]) / sp_arr[i] - 1.0) * 100.0
        ndx_dd_6m[i] = (np.min(ndx_arr[i + 1 : i + 127]) / ndx_arr[i] - 1.0) * 100.0
    for i in range(n_total - 252):
        sp_dd_1y[i] = (np.min(sp_arr[i + 1 : i + 253]) / sp_arr[i] - 1.0) * 100.0
        ndx_dd_1y[i] = (np.min(ndx_arr[i + 1 : i + 253]) / ndx_arr[i] - 1.0) * 100.0

    hist["sp_dd_6m"] = sp_dd_6m
    hist["sp_dd_1y"] = sp_dd_1y
    hist["ndx_dd_6m"] = ndx_dd_6m
    hist["ndx_dd_1y"] = ndx_dd_1y

    valid = hist.dropna(subset=["ma_dev", "sp_6m", "sp_1y", "ndx_6m", "ndx_1y"]).copy()
    valid["dist"] = np.sqrt(
        ((valid["^VIX"] - cur_vix) / 5.0) ** 2 + ((valid["ma_dev"] - cur_ma_dev) / 3.0) ** 2
    )

    # 分级匹配：先严选，样本不足则逐步放宽；若极端行情仍不足 15 日，则退化为欧氏距离最近的 Top 40 日
    vix_tol, ma_tol = 3.5, 3.0
    matched = valid[
        (valid["^VIX"] - cur_vix).abs().le(vix_tol)
        & (valid["ma_dev"] - cur_ma_dev).abs().le(ma_tol)
    ]
    criteria_str = (
        f"VIX ∈ [{max(8.0, cur_vix - vix_tol):.1f}, {cur_vix + vix_tol:.1f}] "
        f"且 200MA偏离 ∈ [{cur_ma_dev - ma_tol:+.1f}%, {cur_ma_dev + ma_tol:+.1f}%]"
    )

    if len(matched) < 40:
        vix_tol, ma_tol = 5.5, 5.0
        matched = valid[
            (valid["^VIX"] - cur_vix).abs().le(vix_tol)
            & (valid["ma_dev"] - cur_ma_dev).abs().le(ma_tol)
        ]
        criteria_str = (
            f"VIX ∈ [{max(8.0, cur_vix - vix_tol):.1f}, {cur_vix + vix_tol:.1f}] "
            f"且 200MA偏离 ∈ [{cur_ma_dev - ma_tol:+.1f}%, {cur_ma_dev + ma_tol:+.1f}%]"
        )

    if len(matched) < 25:
        vix_tol, ma_tol = 8.0, 8.0
        matched = valid[
            (valid["^VIX"] - cur_vix).abs().le(vix_tol)
            & (valid["ma_dev"] - cur_ma_dev).abs().le(ma_tol)
        ]
        criteria_str = (
            f"VIX ∈ [{max(8.0, cur_vix - vix_tol):.1f}, {cur_vix + vix_tol:.1f}] "
            f"且 200MA偏离 ∈ [{cur_ma_dev - ma_tol:+.1f}%, {cur_ma_dev + ma_tol:+.1f}%]"
        )

    if len(matched) < 15:
        k_nearest = min(40, len(valid))
        matched = valid.nsmallest(k_nearest, "dist")
        criteria_str = f"极端行情最近邻匹配 (欧氏距离 Top {k_nearest} 交易日)"

    def calc_stats(ret_series, dd_series):
        arr = ret_series.dropna().values
        dd_arr = dd_series.dropna().values
        if len(arr) == 0:
            return {
                "wr": 50,
                "p10": 0.0,
                "p25": 0.0,
                "p50": 0.0,
                "p75": 0.0,
                "p90": 0.0,
                "avg": 0.0,
                "mdd": -15.0,
                "dd": -15.0,
            }
        mdd_val = round(float(np.percentile(dd_arr, 15)), 1) if len(dd_arr) > 0 else -15.0
        return {
            "wr": int(round_half_up(np.mean(arr > 0) * 100)),
            "p10": round(float(np.percentile(arr, 10)), 1),
            "p25": round(float(np.percentile(arr, 25)), 1),
            "p50": round(float(np.percentile(arr, 50)), 1),
            "p75": round(float(np.percentile(arr, 75)), 1),
            "p90": round(float(np.percentile(arr, 90)), 1),
            "avg": round(float(np.mean(arr)), 1),
            "mdd": mdd_val,
            "dd": mdd_val,  # 兼容旧字段名
        }

    # 按欧氏距离排序并去重（至少间隔 90 个自然日）选出 Top 5 独立历史相似日期
    ranked = valid.sort_values("dist")
    analogs = []
    picked_dates = []
    for dt_idx, row in ranked.iterrows():
        if all(abs((dt_idx - pd_dt).days) >= 90 for pd_dt in picked_dates):
            picked_dates.append(dt_idx)
            analogs.append(
                {
                    "date": dt_idx.strftime("%Y-%m-%d"),
                    "vix": round(float(row["^VIX"]), 1),
                    "maDev": round(float(row["ma_dev"]), 1),
                    "sp6m": round(float(row["sp_6m"]), 1),
                    "sp1y": round(float(row["sp_1y"]), 1),
                    "ndx1y": round(float(row["ndx_1y"]), 1),
                }
            )
        if len(analogs) >= 5:
            break

    def calc_base(ret_series):
        arr = ret_series.dropna().values
        if len(arr) == 0:
            return {"wr": 50, "avg": 0.0}
        return {
            "wr": int(round_half_up(np.mean(arr > 0) * 100)),
            "avg": round(float(np.mean(arr)), 1),
        }

    return {
        "period": f"{valid.index[0].strftime('%Y-%m-%d')} ~ {valid.index[-1].strftime('%Y-%m-%d')}",
        "criteria": criteria_str,
        "sampleCount": int(len(matched)),
        "totalDays": int(len(valid)),
        "baseline": {
            "sp500": {
                "6m": calc_base(valid["sp_6m"]),
                "1y": calc_base(valid["sp_1y"]),
            },
            "nasdaq": {
                "6m": calc_base(valid["ndx_6m"]),
                "1y": calc_base(valid["ndx_1y"]),
            },
        },
        "sp500": {
            "6m": calc_stats(matched["sp_6m"], matched["sp_dd_6m"]),
            "1y": calc_stats(matched["sp_1y"], matched["sp_dd_1y"]),
        },
        "nasdaq": {
            "6m": calc_stats(matched["ndx_6m"], matched["ndx_dd_6m"]),
            "1y": calc_stats(matched["ndx_1y"], matched["ndx_dd_1y"]),
        },
        "analogs": analogs,
    }


def fetch_fred_latest(series_id, fallback_val, fallback_date):
    """从美联储 FRED 公开 CSV 接口抓取最新有效观测值与观测日期，异常时回退基准值。"""
    start_year = max(2020, datetime.now(timezone.utc).year - 1)
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start_year}-01-01"
    for attempt in range(2):
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": "us-stock-dashboard/1.0"},
                timeout=15,
            )
            if resp.status_code == 200 and resp.text:
                lines = resp.text.splitlines()
                for raw_line in reversed(lines[1:]):
                    line = raw_line.strip()
                    if not line or "," not in line:
                        continue
                    date_str, val_str = line.split(",", 1)
                    date_str = date_str.strip()
                    val_str = val_str.strip()
                    if not val_str or val_str == ".":
                        continue
                    val = round(float(val_str), 2)
                    if math.isfinite(val):
                        return val, date_str, f"美联储 FRED {series_id} ({date_str})"
        except Exception as exc:
            if attempt == 1:
                print(f"  ⚠️ FRED {series_id} 抓取异常，回退基准值 ({fallback_date}): {exc}")
    return (
        round(float(fallback_val), 2),
        fallback_date,
        f"美联储 FRED {series_id} ({fallback_date} 核验回退)",
    )


def fetch_market_metrics():
    print("[1/4] 正在抓取美股核心行情、200日均线、QDII 场内 ETF 与权威估值数据...")
    prev_market = load_previous_market()
    prev_qdii = prev_market.get("qdii", {}) if isinstance(prev_market.get("qdii"), dict) else {}

    def prev_or_static(key, qdii_code=None):
        if qdii_code and isinstance(prev_qdii.get(qdii_code), dict):
            val = prev_qdii[qdii_code].get("price")
            if isinstance(val, (int, float)) and math.isfinite(val):
                return float(val)
        val = prev_market.get(key)
        if isinstance(val, (int, float)) and math.isfinite(val):
            return float(val)
        return STATIC_PRICE_FALLBACKS[qdii_code or key]

    tickers = [
        "^GSPC",
        "^NDX",
        "QQQ",
        "^VIX",
        "TLT",
        "GLD",
        "513500.SS",
        "513100.SS",
        "159941.SZ",
        "CNY=X",
    ]
    # 使用 period='2y' 确保 200 日均线预热后，最近 60 个交易日均有完整 SMA200 数据
    try:
        raw_df = yf.download(tickers, period="2y", progress=False, auto_adjust=False)
        df = _extract_close_frame(raw_df, tickers)
    except Exception as exc:
        print(f"  ⚠️ Yahoo Finance 抓取异常: {exc}")
        df = pd.DataFrame()

    expected_session, next_close = completed_session(datetime.now(timezone.utc))

    def us_daily_close(ticker):
        series = _safe_series(df, ticker).sort_index()
        if series.empty:
            return series
        return series[series.index.strftime("%Y-%m-%d") <= expected_session]

    def observed_date(series):
        return None if series.empty else series.index[-1].strftime("%Y-%m-%d")

    # 标普 500 与 200 日均线
    sp_series = us_daily_close("^GSPC")
    history60d = []
    if len(sp_series) > 0:
        last_trade_date = sp_series.index[-1].strftime("%Y-%m-%d")
        sp_ma200_series = sp_series.rolling(window=200).mean()
        sp_latest = float(sp_series.iloc[-1])
        valid_ma = sp_ma200_series.dropna()
        sp_200ma = float(valid_ma.iloc[-1]) if len(valid_ma) > 0 else float(sp_series.mean())
        tail_sp = sp_series.tail(60)
        for dt_idx, val in tail_sp.items():
            ma_val = sp_ma200_series.loc[dt_idx]
            if pd.notna(val) and pd.notna(ma_val):
                history60d.append(
                    {
                        "d": dt_idx.strftime("%m-%d"),
                        "p": round(float(val), 1),
                        "ma": round(float(ma_val), 1),
                    }
                )
    else:
        print("  ⚠️ 未获取到 ^GSPC 行情，回退到本地最近快照。")
        last_trade_date = str(prev_market.get("lastTradeDate", ""))
        sp_latest = prev_or_static("sp500")
        sp_200ma = prev_or_static("sp500_200ma")
        if isinstance(prev_market.get("history60d"), list):
            history60d = prev_market["history60d"]

    sp_ma_dev = float(((sp_latest - sp_200ma) / sp_200ma) * 100.0) if sp_200ma > 0 else 0.0

    # 纳斯达克 100 与真实 200 日均线
    ndx_series = us_daily_close("^NDX")
    history60d_nasdaq = []
    if len(ndx_series) > 0:
        ndx_latest = float(ndx_series.iloc[-1])
        ndx_ma_series = ndx_series.rolling(window=200).mean()
        ndx_ma_valid = ndx_ma_series.dropna()
        ndx_200ma = float(ndx_ma_valid.iloc[-1]) if len(ndx_ma_valid) > 0 else float(ndx_series.mean())
        tail_ndx = ndx_series.tail(60)
        for dt_idx, val in tail_ndx.items():
            ma_val = ndx_ma_series.loc[dt_idx]
            if pd.notna(val) and pd.notna(ma_val):
                history60d_nasdaq.append(
                    {
                        "d": dt_idx.strftime("%m-%d"),
                        "p": round(float(val), 1),
                        "ma": round(float(ma_val), 1),
                    }
                )
    else:
        qqq_series = us_daily_close("QQQ")
        if len(qqq_series) > 0:
            ndx_latest = float(qqq_series.iloc[-1]) * 48.5
            qqq_ma_series = qqq_series.rolling(window=200).mean()
            qqq_ma_valid = qqq_ma_series.dropna()
            ndx_200ma = (
                float(qqq_ma_valid.iloc[-1]) * 48.5
                if len(qqq_ma_valid) > 0
                else ndx_latest
            )
            tail_qqq = qqq_series.tail(60)
            for dt_idx, val in tail_qqq.items():
                ma_val = qqq_ma_series.loc[dt_idx]
                if pd.notna(val) and pd.notna(ma_val):
                    history60d_nasdaq.append(
                        {
                            "d": dt_idx.strftime("%m-%d"),
                            "p": round(float(val) * 48.5, 1),
                            "ma": round(float(ma_val) * 48.5, 1),
                        }
                    )
        else:
            ndx_latest = prev_or_static("nasdaq")
            ndx_200ma = prev_or_static("nasdaq_200ma")
            if isinstance(prev_market.get("history60d_nasdaq"), list):
                history60d_nasdaq = prev_market["history60d_nasdaq"]

    ndx_ma_dev = float(((ndx_latest - ndx_200ma) / ndx_200ma) * 100.0) if ndx_200ma > 0 else 0.0

    # VIX
    vix_series = us_daily_close("^VIX")
    if len(vix_series) > 0:
        vix_latest = float(vix_series.iloc[-1])
        vix_50ma_valid = vix_series.rolling(window=50).mean().dropna()
        vix_50ma = float(vix_50ma_valid.iloc[-1]) if len(vix_50ma_valid) > 0 else vix_latest
    else:
        vix_latest = prev_or_static("vix")
        vix_50ma = prev_or_static("vix_50ma")

    # TLT & GLD & QDII ETF & 汇率
    def safe_last(col, fallback, decimals=4):
        s = _safe_series(df, col)
        if len(s) > 0:
            return round(float(s.iloc[-1]), decimals)
        return round(float(fallback), decimals)

    previous_etfs = prev_market.get("etfQuotes")
    previous_etfs = previous_etfs if isinstance(previous_etfs, dict) else {}
    as_of_eastern = datetime.now(ZoneInfo("America/New_York"))
    etf_quotes = {
        ticker.lower(): resolve_etf_quote(
            ((dt.strftime("%Y-%m-%d"), float(value))
             for dt, value in us_daily_close(ticker).items()),
            last_trade_date,
            observed_date(sp_series) == expected_session,
            previous_etfs.get(ticker.lower()),
            as_of_eastern,
        )
        for ticker in ("TLT", "GLD")
    }
    fx_usdcny = safe_last("CNY=X", prev_or_static("usdcny"), 4)
    etf_513500 = safe_last("513500.SS", prev_or_static("513500", "513500"), 3)
    etf_513100 = safe_last("513100.SS", prev_or_static("513100", "513100"), 3)
    etf_159941 = safe_last("159941.SZ", prev_or_static("159941", "159941"), 3)

    # 情绪指数与 20 年真实回测
    fg_score, fg_source = get_verified_fear_greed()
    fg_cn, fg_en = classify_fear_greed(fg_score)
    backtest_res = compute_real_backtest(vix_latest, sp_ma_dev, prev_market.get("backtest"))

    # 权威机构估值核验基准 + FRED 实时利率数据
    prev_dates = prev_market.get("fieldDates") if isinstance(prev_market.get("fieldDates"), dict) else {}

    def prev_macro(key, default_val, default_date):
        val = prev_market.get(key)
        d = prev_dates.get(key)
        # 仅当上一份快照有明确观测日期且不旧于核验基准日期时才沿用，避免旧值覆盖新基准
        if (
            isinstance(val, (int, float))
            and math.isfinite(val)
            and isinstance(d, str)
            and d >= default_date
        ):
            return float(val), d
        return float(default_val), default_date

    fb_dgs10, fb_dgs10_date = prev_macro(
        "bondYield10y", VERIFIED_BENCHMARKS["bondYield10y"], VERIFIED_DATES["bondYield10y"]
    )
    fb_t10y2y, fb_t10y2y_date = prev_macro(
        "yieldCurve", VERIFIED_BENCHMARKS["yieldCurve"], VERIFIED_DATES["yieldCurve"]
    )
    bond_yield_10y, dgs10_date, dgs10_src = fetch_fred_latest("DGS10", fb_dgs10, fb_dgs10_date)
    yield_curve, t10y2y_date, t10y2y_src = fetch_fred_latest("T10Y2Y", fb_t10y2y, fb_t10y2y_date)

    forward_pe_sp = VERIFIED_BENCHMARKS["forwardPE_sp500"]
    forward_pe_ndx = VERIFIED_BENCHMARKS["forwardPE_nasdaq"]
    cape = VERIFIED_BENCHMARKS["cape"]
    buffett = VERIFIED_BENCHMARKS["buffett"]
    pmi = VERIFIED_BENCHMARKS["pmi"]

    fg_obs_date = last_trade_date if ("API" in fg_source or "镜像" in fg_source) else VERIFIED_DATE
    field_dates = {
        "indices": last_trade_date,
        "vix": observed_date(vix_series) or last_trade_date,
        "fearGreed": fg_obs_date,
        "bondYield10y": dgs10_date,
        "yieldCurve": t10y2y_date,
        "forwardPE_sp500": VERIFIED_DATES["forwardPE_sp500"],
        "forwardPE_nasdaq": VERIFIED_DATES["forwardPE_nasdaq"],
        "cape": VERIFIED_DATES["cape"],
        "buffett": VERIFIED_DATES["buffett"],
        "pmi": VERIFIED_DATES["pmi"],
    }

    print("[2/4] 最新核验行情汇总:")
    print(f"  • S&P 500: {sp_latest:.2f} (200MA: {sp_200ma:.2f}, 偏离度: {sp_ma_dev:+.2f}%) [源: S&P Dow Jones]")
    print(f"  • 纳斯达克100: {ndx_latest:.2f} (200MA: {ndx_200ma:.2f}, 偏离度: {ndx_ma_dev:+.2f}%) [源: Nasdaq]")
    print(f"  • VIX: {vix_latest:.2f} (50MA: {vix_50ma:.2f}) [源: CBOE]")
    print(f"  • CNN 恐惧与贪婪指数: {fg_score}/100 ({fg_cn} {fg_en}) [源: {fg_source}]")
    print(f"  • 标普500 前瞻 P/E: {forward_pe_sp}x [源: FactSet Earnings Insight, {field_dates['forwardPE_sp500']}]")
    print(
        f"  • 纳指100 前瞻 P/E: {forward_pe_ndx}x ({describe_nasdaq_pe(forward_pe_ndx)}) "
        f"[源: MacroMicro / Yardeni, {field_dates['forwardPE_nasdaq']}]"
    )
    print(
        f"  • Shiller CAPE: {cape} ({field_dates['cape']}) | 巴菲特指标: {buffett}% ({field_dates['buffett']})"
    )
    print(
        f"  • 10Y美债: {bond_yield_10y:.2f}% ({dgs10_date}) | 10Y-2Y利差: {yield_curve:+.2f}% ({t10y2y_date}) | "
        f"PMI: {pmi:.1f} ({field_dates['pmi']})"
    )
    print(
        f"  • history60d: {len(history60d)} 个交易日 | 回测样本: {backtest_res['sampleCount']} 日"
    )

    return {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "verifiedDate": VERIFIED_DATE,
        "lastTradeDate": last_trade_date,
        "indexCloseVerified": observed_date(sp_series) == expected_session,
        "freshUntil": next_close if observed_date(sp_series) == expected_session else None,
        "coreCloseDates": dict(zip(CORE_KEYS, (observed_date(sp_series), observed_date(ndx_series), observed_date(vix_series)))),
        "fieldDates": field_dates,
        "sp500": round(sp_latest, 1),
        "sp500_200ma": round(sp_200ma, 1),
        "nasdaq": round(ndx_latest, 1),
        "nasdaq_200ma": round(ndx_200ma, 1),
        "vix": round(vix_latest, 2),
        "vix_50ma": round(vix_50ma, 2),
        "fearGreed": fg_score,
        "fearGreedLabel": fg_cn,
        "forwardPE_sp500": forward_pe_sp,
        "forwardPE_nasdaq": forward_pe_ndx,
        "forwardPE": forward_pe_sp,  # 兼容字段
        "cape": cape,
        "buffett": buffett,
        "bondYield10y": bond_yield_10y,
        "pmi": pmi,
        "ma200dev": round(sp_ma_dev, 1),
        "ma200dev_nasdaq": round(ndx_ma_dev, 1),
        "tlt": None if etf_quotes["tlt"]["stale"] else etf_quotes["tlt"]["close"],
        "gld": None if etf_quotes["gld"]["stale"] else etf_quotes["gld"]["close"],
        "etfQuotes": etf_quotes,
        "yieldCurve": yield_curve,
        "usdcny": fx_usdcny,
        "history60d": history60d,
        "history60d_nasdaq": history60d_nasdaq,
        "backtest": backtest_res,
        "qdii": {
            "513500": {"name": "博时标普500ETF", "price": etf_513500},
            "513100": {"name": "国泰纳指100ETF", "price": etf_513100},
            "159941": {"name": "广发纳指100ETF", "price": etf_159941},
        },
        "sources": {
            "vix": "CBOE (芝加哥期权交易所)",
            "fearGreed": fg_source,
            "forwardPE_sp500": f"FactSet Earnings Insight ({field_dates['forwardPE_sp500']} 核验)",
            "forwardPE_nasdaq": f"MacroMicro / Yardeni Research ({field_dates['forwardPE_nasdaq']} 核验)",
            "cape": f"Robert Shiller / Multpl ({field_dates['cape']} 核验)",
            "buffett": f"美联储 FRED / MacroMicro (Wilshire 5000 / GDP, {field_dates['buffett']} 核验)",
            "bondYield10y": dgs10_src,
            "yieldCurve": t10y2y_src,
            "pmi": f"ISM 制造业 PMI ({field_dates['pmi']} 核验)",
        },
    }


def calculate_composite_signal(data):
    """多因子加权综合评分模型（与前端 compositeScore / getSignalBrief 保持 100% 数值与分层一致）"""
    vix = float(data["vix"])
    fg = max(0, min(100, int(round_half_up(data["fearGreed"]))))
    pe_sp = float(data["forwardPE_sp500"])
    pe_ndx = float(data["forwardPE_nasdaq"])
    cape = float(data["cape"])
    buff = float(data["buffett"])
    ma = float(data["ma200dev"])

    # 评分映射 (0 = 极度恐慌/强烈加仓, 100 = 极度贪婪/强烈减仓)
    vix_s = 90 if vix < 12 else 70 if vix < 15 else 50 if vix < 20 else 35 if vix < 25 else 20 if vix < 35 else 5
    fg_s = fg

    pe_sp_s = (
        8 if pe_sp < 13 else
        22 if pe_sp < 16 else
        38 if pe_sp < 18 else
        52 if pe_sp < 20 else
        65 if pe_sp < 22 else
        80 if pe_sp < 25 else
        92
    )
    pe_ndx_s = 10 if pe_ndx < 16 else 25 if pe_ndx < 19 else 40 if pe_ndx < 22 else 60 if pe_ndx < 25 else 80
    pe_s = round_half_up(pe_sp_s * 0.5 + pe_ndx_s * 0.5)

    cape_s = 8 if cape < 15 else 20 if cape < 20 else 40 if cape < 25 else 55 if cape < 30 else 72 if cape < 35 else 90
    buff_s = 10 if buff < 80 else 28 if buff < 110 else 48 if buff < 145 else 68 if buff < 175 else 88
    ma_s = 5 if ma < -15 else 20 if ma < -5 else 42 if ma < 5 else 62 if ma < 15 else 85

    composite = round_half_up(
        vix_s * 0.17
        + fg_s * 0.18
        + pe_s * 0.20
        + cape_s * 0.15
        + buff_s * 0.14
        + ma_s * 0.16
    )

    fg_cn, _ = classify_fear_greed(fg)
    snapshot = f"CNN 情绪 {fg}({fg_cn})、VIX {vix:.1f}、标普前瞻P/E {pe_sp}x、200MA偏离 {ma:+.1f}%"

    if composite <= 15:
        action = {
            "code": "strong_buy",
            "label": "强烈加仓",
            "emoji": "🟢",
            "color": "#22c55e",
            "desc": f"市场处于历史极度恐慌/超跌低估区间（{snapshot}），历史 1 年正收益胜率突出，适合分批大额建仓。",
        }
    elif composite <= 30:
        action = {
            "code": "buy",
            "label": "适度加仓",
            "emoji": "🟢",
            "color": "#4ade80",
            "desc": f"市场情绪明显偏悲观且估值具备吸引力（{snapshot}），建议按金字塔计划分批追加指数筹码。",
        }
    elif composite <= 45:
        action = {
            "code": "lean_buy",
            "label": "偏向加仓",
            "emoji": "🟡",
            "color": "#a3e635",
            "desc": f"估值与情绪处于偏低区间（{snapshot}），正常定投基础上可适度提高单期定投倍率。",
        }
    elif composite <= 55:
        action = {
            "code": "hold",
            "label": "持有 / 正常定投",
            "emoji": "⚪",
            "color": "#fbbf24",
            "desc": f"多因子指标整体中性（{snapshot}），维持既定定投节奏，不追高也不恐慌。",
        }
    elif composite <= 70:
        action = {
            "code": "lean_sell",
            "label": "偏向谨慎",
            "emoji": "🟡",
            "color": "#fb923c",
            "desc": f"市场情绪或估值偏热（{snapshot}），建议暂缓额外大额追加，保留防守现金仓位。",
        }
    elif composite <= 85:
        action = {
            "code": "sell",
            "label": "适度减仓",
            "emoji": "🔴",
            "color": "#f97316",
            "desc": f"市场进入贪婪高估区间（{snapshot}），建议分批止盈 15%-20% 仓位并转入货币基金/短债防守。",
        }
    else:
        action = {
            "code": "strong_sell",
            "label": "强烈减仓",
            "emoji": "🔴",
            "color": "#ef4444",
            "desc": f"市场处于历史级极度贪婪过热区（{snapshot}），严禁追高或加杠杆，建议分批大幅锁定盈利。",
        }

    return composite, action


def evaluate_alert_triggers(data, composite):
    """评估是否命中极值预警条件"""
    reasons = []
    if composite <= ALERT_THRESHOLDS["extreme_fear_score"]:
        reasons.append(f"极度恐慌加仓信号 (综合得分 {composite} ≤ {ALERT_THRESHOLDS['extreme_fear_score']})")
    if float(data["vix"]) >= ALERT_THRESHOLDS["extreme_vix"]:
        reasons.append(f"VIX 波动率飙升 ({data['vix']:.2f} ≥ {ALERT_THRESHOLDS['extreme_vix']:.0f})")
    if composite >= ALERT_THRESHOLDS["extreme_greed_score"]:
        reasons.append(f"极度贪婪减仓信号 (综合得分 {composite} ≥ {ALERT_THRESHOLDS['extreme_greed_score']})")
    if float(data["ma200dev"]) <= ALERT_THRESHOLDS["ma200_breakdown_pct"]:
        reasons.append(
            f"标普500 跌破 200 日均线 ({data['ma200dev']:+.1f}% ≤ {ALERT_THRESHOLDS['ma200_breakdown_pct']:.0f}%)"
        )
    return len(reasons) > 0, reasons


def detect_webhook_channel(webhook_url, explicit_channel="auto"):
    """根据显式参数或 Webhook URL 域名识别推送渠道"""
    if explicit_channel and explicit_channel != "auto":
        return explicit_channel.lower()
    host = urlparse(webhook_url).netloc.lower()
    if "feishu.cn" in host or "larksuite.com" in host:
        return "feishu"
    if "dingtalk.com" in host:
        return "dingtalk"
    if "qyapi.weixin.qq.com" in host:
        return "wecom"
    if "api.telegram.org" in host:
        return "telegram"
    return "generic"


def build_webhook_payload(
    channel,
    data,
    composite,
    action,
    alert_triggered,
    alert_reasons,
    webhook_url="",
    telegram_chat_id=None,
):
    """构造适配飞书 / 钉钉 / 企业微信 / Telegram / 通用 Webhook 的 JSON 负载"""
    fg_cn, fg_en = classify_fear_greed(data["fearGreed"])
    tag = "极值预警" if alert_triggered else "每日同步播报"
    title = f"{action['emoji']} 【美股投资信号看板 · {tag}】{action['label']} ({composite}/100)"
    trigger_line = "；".join(alert_reasons) if alert_reasons else "常规同步播报（未命中极端阈值）"

    md_lines = [
        f"**综合决策建议**: {action['emoji']} {action['label']}（得分 **{composite}/100**）",
        f"**触发说明**: {trigger_line}",
        f"- **S&P 500**: {data['sp500']}（200MA: {data['sp500_200ma']}，偏离 {data['ma200dev']:+.1f}%）",
        f"- **纳斯达克100**: {data['nasdaq']}（200MA: {data.get('nasdaq_200ma', '-')}）",
        f"- **VIX 恐慌指数**: {data['vix']} | **CNN 恐惧贪婪**: {data['fearGreed']}/100 ({fg_cn} / {fg_en})",
        f"- **前瞻估值 P/E**: 标普 {data['forwardPE_sp500']}x / 纳指 {data['forwardPE_nasdaq']}x",
        f"- **长期估值**: CAPE {data['cape']} | 巴菲特指标 {data['buffett']}% | USD/CNY {data['usdcny']}",
        f"**策略指引**: {action['desc']}",
        f"_更新时间: {data['date']}_",
    ]
    md_body = "\n".join(md_lines)

    plain_lines = [
        f"综合决策建议: {action['label']} (得分 {composite}/100)",
        f"触发说明: {trigger_line}",
        f"• S&P 500: {data['sp500']} (200MA: {data['sp500_200ma']}, 偏离 {data['ma200dev']:+.1f}%)",
        f"• 纳斯达克100: {data['nasdaq']}",
        f"• VIX: {data['vix']} | CNN F&G: {data['fearGreed']}/100 ({fg_cn} / {fg_en})",
        f"• 前瞻P/E: 标普 {data['forwardPE_sp500']}x | 纳指 {data['forwardPE_nasdaq']}x",
        f"• 长期估值: CAPE {data['cape']} | 巴菲特指标 {data['buffett']}%",
        f"策略指引: {action['desc']}",
        f"更新时间: {data['date']}",
    ]
    plain_body = "\n".join(plain_lines)

    if channel == "feishu":
        template_color = (
            "green" if composite <= 30 else
            "red" if composite >= 75 else
            "orange" if composite >= 56 else
            "blue"
        )
        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": template_color,
                },
                "elements": [{"tag": "markdown", "content": md_body}],
            },
        }

    if channel == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {
                "title": title,
                "text": f"### {title}\n\n{md_body}",
            },
        }

    if channel == "wecom":
        return {
            "msgtype": "markdown",
            "markdown": {
                "content": f"### {title}\n{md_body}",
            },
        }

    if channel == "telegram":
        parsed_qs = parse_qs(urlparse(webhook_url).query)
        chat_id = (
            telegram_chat_id
            or (parsed_qs.get("chat_id", [None])[0])
            or os.environ.get("TELEGRAM_CHAT_ID")
        )
        tg_body = {"text": f"{title}\n\n{plain_body}"}
        if chat_id:
            tg_body["chat_id"] = chat_id
        return tg_body

    return {
        "title": title,
        "text": f"{title}\n\n{plain_body}",
        "alertTriggered": alert_triggered,
        "alertReasons": alert_reasons,
        "signal": {"compositeScore": composite, "action": action},
        "market": {
            "date": data["date"],
            "sp500": data["sp500"],
            "sp500_200ma": data["sp500_200ma"],
            "nasdaq": data["nasdaq"],
            "vix": data["vix"],
            "fearGreed": data["fearGreed"],
            "fearGreedLabel": fg_cn,
            "forwardPE_sp500": data["forwardPE_sp500"],
            "forwardPE_nasdaq": data["forwardPE_nasdaq"],
            "cape": data["cape"],
            "buffett": data["buffett"],
            "ma200dev": data["ma200dev"],
        },
    }


def send_webhook(
    webhook_url,
    data,
    composite,
    action,
    alert_triggered,
    alert_reasons,
    channel="auto",
    telegram_chat_id=None,
    dry_run=False,
):
    """发送 Webhook 通知，返回是否成功"""
    parsed = urlparse(webhook_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        print(f"[4/4] ⚠️ Webhook URL 格式无效，已跳过推送: {webhook_url}")
        return False

    resolved_channel = detect_webhook_channel(webhook_url, channel)
    req_body = build_webhook_payload(
        channel=resolved_channel,
        data=data,
        composite=composite,
        action=action,
        alert_triggered=alert_triggered,
        alert_reasons=alert_reasons,
        webhook_url=webhook_url,
        telegram_chat_id=telegram_chat_id,
    )

    if dry_run:
        print(f"[4/4] [Dry-Run] 识别渠道: {resolved_channel}，拟发送 JSON 负载如下:")
        print(json.dumps(req_body, ensure_ascii=False, indent=2))
        return True

    if resolved_channel == "telegram" and "chat_id" not in req_body:
        print(
            "[4/4] ⚠️ Telegram 推送缺少 chat_id（请通过 --telegram-chat-id、URL ?chat_id=... 或环境变量 TELEGRAM_CHAT_ID 提供）。"
        )
        return False

    try:
        resp = requests.post(webhook_url, json=req_body, timeout=10)
    except requests.RequestException as exc:
        print(f"[4/4] ⚠️ Webhook ({resolved_channel}) 网络请求失败: {exc}")
        return False

    if not (200 <= resp.status_code < 300):
        print(
            f"[4/4] ⚠️ Webhook ({resolved_channel}) 返回 HTTP {resp.status_code}: "
            f"{resp.text[:200]}"
        )
        return False

    # 校验各平台业务返回码
    try:
        resp_json = resp.json()
        if isinstance(resp_json, dict):
            if resolved_channel == "feishu" and (
                resp_json.get("code", 0) != 0 or resp_json.get("StatusCode", 0) != 0
            ):
                print(f"[4/4] ⚠️ 飞书 Webhook 返回错误: {resp_json}")
                return False
            if resolved_channel in ("dingtalk", "wecom") and resp_json.get("errcode", 0) != 0:
                print(f"[4/4] ⚠️ {resolved_channel} Webhook 返回错误: {resp_json}")
                return False
            if resolved_channel == "telegram" and resp_json.get("ok") is False:
                print(f"[4/4] ⚠️ Telegram Webhook 返回错误: {resp_json}")
                return False
    except ValueError:
        pass

    print(f"[4/4] ✅ Webhook 推送成功 (渠道: {resolved_channel}, HTTP {resp.status_code})")
    return True


def _write_json_strict(path, payload):
    """以严格 JSON（禁用 NaN/Inf）写入目标文件并附带结尾换行"""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(serialized)


def export_json(data, composite, action, alert_triggered, alert_reasons):
    validate_etf_snapshot(data)
    payload = {
        "market": data,
        "signal": {
            "compositeScore": composite,
            "action": action,
            "alertTriggered": alert_triggered,
            "alertReasons": alert_reasons,
            "updatedAt": datetime.now().isoformat(),
        },
    }

    local_path = os.path.join(WORKSPACE_DIR, "market_data.json")
    _write_json_strict(local_path, payload)
    print(f"[3/4] 数据已更新至: {local_path}")

    if ARTIFACT_DIR and os.path.isdir(ARTIFACT_DIR):
        artifact_json = os.path.join(ARTIFACT_DIR, "market_data.json")
        if os.path.normcase(os.path.abspath(artifact_json)) != os.path.normcase(
            os.path.abspath(local_path)
        ):
            _write_json_strict(artifact_json, payload)
            print(f"      数据已同步至 Artifact: {artifact_json}")

    return payload


def main():
    configure_console_utf8()

    parser = argparse.ArgumentParser(
        description="美股指数投资决策助手 — 实时数据同步、20年回测与极值 Webhook 预警"
    )
    parser.add_argument(
        "--webhook",
        type=str,
        default=None,
        help="Webhook 推送地址（自动识别飞书 / 钉钉 / 企业微信 / Telegram 或通用 JSON）",
    )
    parser.add_argument(
        "--alert-only",
        action="store_true",
        help="仅当命中极值预警阈值（得分≤25 / ≥75、VIX≥30 或 跌破200MA≥8%%）时才推送 Webhook",
    )
    parser.add_argument(
        "--channel",
        type=str,
        default="auto",
        choices=["auto", "feishu", "dingtalk", "wecom", "telegram", "generic"],
        help="显式指定 Webhook 渠道格式（默认 auto 自动根据域名识别）",
    )
    parser.add_argument(
        "--telegram-chat-id",
        type=str,
        default=None,
        help="Telegram 推送目标 chat_id（也可写在 URL 参数或环境变量 TELEGRAM_CHAT_ID 中）",
    )
    parser.add_argument(
        "--dry-run-webhook",
        action="store_true",
        help="仅打印将发送的 Webhook JSON 负载而不发起真实 HTTP 请求（用于联调验证）",
    )
    args = parser.parse_args()

    data = fetch_market_metrics()
    workflow_session = os.environ.get("EXPECTED_US_SESSION")
    if workflow_session:
        require_expected_session(data, workflow_session, os.environ.get("NEXT_US_CLOSE_UTC"))
    composite, action = calculate_composite_signal(data)
    alert_triggered, alert_reasons = evaluate_alert_triggers(data, composite)
    export_json(data, composite, action, alert_triggered, alert_reasons)

    if args.webhook:
        if workflow_session and not decisions_ready(data, workflow_session):
            print("[4/4] 核心收盘数据未齐，跳过 Webhook。")
        elif args.alert_only and not alert_triggered:
            print("[4/4] --alert-only 模式：当前未命中极值预警阈值，已跳过 Webhook 推送。")
        else:
            send_webhook(
                webhook_url=args.webhook,
                data=data,
                composite=composite,
                action=action,
                alert_triggered=alert_triggered,
                alert_reasons=alert_reasons,
                channel=args.channel,
                telegram_chat_id=args.telegram_chat_id,
                dry_run=args.dry_run_webhook,
            )
    elif args.alert_only:
        status_msg = "已触发极值预警" if alert_triggered else "未触发极值预警"
        print(f"[4/4] --alert-only 预警检查完成：{status_msg}（未配置 --webhook，仅本地输出）。")
    else:
        print("[4/4] 本地同步完成（未配置 --webhook，跳过推送）。")

    fg_cn, fg_en = classify_fear_greed(data["fearGreed"])
    print("\n" + "=" * 58)
    print(f"{action['emoji']} 【美股投资信号看板】当前综合得分: {composite}/100 -> {action['label']}")
    print(f"• 情绪指数: {data['fearGreed']}/100 ({fg_cn} / {fg_en})")
    print(f"• VIX: {data['vix']} | S&P 500: {data['sp500']} (偏离200MA: {data['ma200dev']:+.1f}%)")
    print(f"• 纳指100: {data['nasdaq']} (200MA: {data['nasdaq_200ma']})")
    print(
        f"• 标普前瞻P/E: {data['forwardPE_sp500']}x | 纳指前瞻P/E: {data['forwardPE_nasdaq']}x | "
        f"CAPE: {data['cape']} | 巴菲特指标: {data['buffett']}%"
    )
    print(
        f"• 10Y美债: {data.get('bondYield10y', 'N/A')}% | 10Y-2Y利差: {data.get('yieldCurve', 'N/A')}% | "
        f"PMI: {data.get('pmi', 'N/A')}"
    )
    if alert_triggered:
        print(f"• 极值预警: 🚨 {'；'.join(alert_reasons)}")
    print(f"• 指引: {action['desc']}")
    print("=" * 58)


if __name__ == "__main__":
    main()
