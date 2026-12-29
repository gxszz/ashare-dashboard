#!/usr/bin/env python3
"""Fetch daily A-share short-term sentiment data via akshare and update data.json.

Designed for GitHub Actions (runs Mon-Fri after market close).
Applies the user's exact rules:
- Main board (10cm) single-stock focus, 5-30 RMB preferred, exclude ST/20cm
- No 1-to-2 strategy; only 趋势战法 / 高位分歧转一致 / 强制空仓
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

import akshare as ak
import pandas as pd

DATA_FILE = Path(__file__).parent / "data.json"
MAX_DAYS = 30  # Retain latest 30 trading days


def beijing_today() -> dt.date:
    tz = dt.timezone(dt.timedelta(hours=8))
    return dt.datetime.now(tz).date()


def weekday_cn(d: dt.date) -> str:
    return ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][d.weekday()]


def is_main_board_10cm(code: str, name: str) -> bool:
    code = str(code).zfill(6)
    if "ST" in str(name).upper() or "退" in str(name):
        return False
    # 沪市主板 60xxxx, 深市主板 00xxxx
    return code.startswith(("600", "601", "603", "605", "000", "001", "002", "003"))


def safe_float(val, default=0.0) -> float:
    try:
        if pd.isna(val):
            return default
        return float(val)
    except Exception:
        return default


def load_existing() -> dict:
    if DATA_FILE.exists():
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[WARN] Failed to load existing data.json: {e}")
    return {"updated_at": "", "daily": {}}


def fetch_indices() -> tuple[list[dict], float, float]:
    """Return (index_cards, total_turnover_yi, avg_prev_placeholder)."""
    targets = [
        ("sh000001", "上证指数"),
        ("sz399001", "深证成指"),
        ("sz399006", "创业板指"),
        ("sh000688", "科创50"),
    ]
    df = ak.stock_zh_index_spot_em(symbol="沪深重要指数")
    cards = []
    turnover_sum = 0.0
    for code, name in targets:
        short = code[2:]
        row = df[df["代码"].astype(str) == short]
        if row.empty:
            cards.append({"name": name, "val": "--", "chg": "--", "up": True})
            continue
        r = row.iloc[0]
        price = safe_float(r.get("最新价"))
        pct = safe_float(r.get("涨跌幅"))
        amt = safe_float(r.get("成交额")) / 1e8  # 转亿元
        if short in ("000001", "399001"):
            turnover_sum += amt
        cards.append({
            "name": name,
            "val": f"{price:.2f}",
            "chg": f"{pct:+.2f}%",
            "up": pct >= 0,
        })
    return cards, turnover_sum, 0.0


def fetch_breadth() -> tuple[int, int]:
    """Return (up_count, down_count)."""
    try:
        df = ak.stock_zh_a_spot_em()
        pct = pd.to_numeric(df["涨跌幅"], errors="coerce")
        up = int((pct > 0).sum())
        down = int((pct < 0).sum())
        return up, down
    except Exception as e:
        print(f"[WARN] fetch_breadth failed: {e}")
        return 0, 0


def build_entry(target_date: dt.date, existing_daily: dict) -> dict | None:
    date_str = target_date.strftime("%Y-%m-%d")
    ymd = target_date.strftime("%Y%m%d")

    # 1. Limit-up pool (returns empty on holidays/weekends)
    zt_df = ak.stock_zt_pool_em(date=ymd)
    if zt_df is None or zt_df.empty:
        print(f"[INFO] No limit-up data for {date_str} (likely non-trading day or not ready).")
        return None

    # Exclude ST
    if "名称" in zt_df.columns:
        zt_clean = zt_df[~zt_df["名称"].astype(str).str.upper().str.contains("ST|退", regex=True)].copy()
    else:
        zt_clean = zt_df.copy()

    zt_count = len(zt_clean)

    # 2. Broken limit-up pool
    try:
        zb_df = ak.stock_zt_pool_zbgc_em(date=ymd)
        zb_count = len(zb_df) if zb_df is not None else 0
    except Exception:
        zb_count = 0

    # 3. Limit-down pool
    try:
        dt_df = ak.stock_zt_pool_dtgc_em(date=ymd)
        dt_count = len(dt_df) if dt_df is not None else 0
    except Exception:
        dt_count = 0

    seal_rate = round((zt_count / (zt_count + zb_count)) * 100, 1) if (zt_count + zb_count) > 0 else 0.0

    # 4. Consecutive boards & height
    lb_col = "连板数" if "连板数" in zt_clean.columns else None
    max_lb = int(pd.to_numeric(zt_clean[lb_col], errors="coerce").max()) if lb_col and zt_count > 0 else 1
    lb_df = zt_clean[pd.to_numeric(zt_clean[lb_col], errors="coerce") >= 2] if lb_col else pd.DataFrame()
    lb_count = len(lb_df)

    # Calculate progression rate vs latest prior day in existing_daily
    prior_dates = sorted([k for k in existing_daily.keys() if k < date_str])
    prev_lb_total = 0
    prev_turnover_wan = None
    if prior_dates:
        prev = existing_daily[prior_dates[-1]]
        prev_lb_total = int(prev.get("raw", {}).get("lb_count", 0))
        prev_turnover_wan = prev.get("raw", {}).get("turnover_wan")

    if prev_lb_total > 0 and lb_col:
        promoted = len(zt_clean[pd.to_numeric(zt_clean[lb_col], errors="coerce") >= 3])
        promo_rate = round(min(100.0, (promoted / prev_lb_total) * 100), 2)
    else:
        promo_rate = round((lb_count / zt_count) * 100, 2) if zt_count > 0 else 0.0

    # Highest board stock name
    top_name = "--"
    if lb_col and zt_count > 0:
        top_row = zt_clean.sort_values(by=lb_col, ascending=False).iloc[0]
        top_name = f"{top_row.get('名称', '--')} ({max_lb}连板)"

    # 5. Indices & turnover & breadth
    try:
        indices, turnover_yi, _ = fetch_indices()
    except Exception as e:
        print(f"[WARN] fetch_indices failed: {e}")
        indices, turnover_yi = [], 0.0

    turnover_wan = round(turnover_yi / 10000, 3) if turnover_yi > 0 else 0.0
    if prev_turnover_wan and turnover_wan > 0:
        diff_yi = round((turnover_wan - prev_turnover_wan) * 10000)
        vol_sub = f"较上日{'放量' if diff_yi >= 0 else '缩量'} {abs(diff_yi)} 亿元"
    else:
        vol_sub = "沪深两市成交额"

    up_cnt, down_cnt = fetch_breadth()
    total_cnt = up_cnt + down_cnt
    up_pct = round((up_cnt / total_cnt) * 100, 1) if total_cnt > 0 else 0.0

    # 6. Rule-based sentiment cycle & strategy switch (exact user thresholds)
    if promo_rate < 25 or seal_rate < 60 or dt_count >= zt_count or down_cnt > 4000:
        cycle = "冰点退潮 · 强分歧防守期"
        cycle_tone = "green"
        mode = "强制空仓 · 挂 1 天期国债逆回购"
        position = "0%（空仓防守）"
        pos_tone = "green"
        reason = (
            f"封板率 {seal_rate}%、晋级率 {promo_rate}%、跌停 {dt_count} 家 vs 涨停 {zt_count} 家，"
            "满足退潮/冰点防守条件。今日无合格趋势低吸或高位分歧转一致买点，勿做随手单。"
        )
    elif turnover_wan >= 1.5 and max_lb >= 4 and promo_rate >= 40:
        cycle = "放量强修复 · 主升博弈期"
        cycle_tone = "red"
        mode = "高位分歧转一致 / 主线趋势核心重仓"
        position = "重仓单吊（80%–100%）"
        pos_tone = "red"
        reason = (
            f"成交额站稳 {turnover_wan:.2f} 万亿、连板高度 {max_lb} 板、晋级率 {promo_rate}%，"
            "情绪与量能共振，可重仓单吊核心锚点，严守 -3% ~ -4% 硬止损。"
        )
    else:
        cycle = "地量弱修复 · 主线局部轮动"
        cycle_tone = "amber"
        mode = "趋势低吸主线中军 / 高位分歧转一致"
        position = "半仓以内（≤50%）"
        pos_tone = "amber"
        reason = (
            f"成交额 {turnover_wan:.2f} 万亿（不足 1.5 万亿），封板率 {seal_rate}%、"
            "适合半仓试错前排核心，若早盘主线闷杀则切回空仓挂 1 天期国债逆回购。"
        )

    # 7. Group top sectors from limit-up pool
    ind_col = "所属行业" if "所属行业" in zt_clean.columns else None
    sectors = []
    if ind_col:
        top_inds = zt_clean[ind_col].value_counts().head(3).index.tolist()
        tones = ["red", "blue", "purple"]
        for i, ind in enumerate(top_inds):
            sub_df = zt_clean[zt_clean[ind_col] == ind].copy()
            if lb_col:
                sub_df = sub_df.sort_values(by=[lb_col, "成交额"], ascending=[False, False])
            stocks = []
            for _, row in sub_df.head(4).iterrows():
                code = str(row.get("代码", "")).zfill(6)
                name = str(row.get("名称", ""))
                lb_num = int(safe_float(row.get("连板数"), 1))
                price = safe_float(row.get("最新价"))
                turn = safe_float(row.get("换手率"))
                status = f"{lb_num}连板" if lb_num >= 2 else "首板涨停"
                if price > 0:
                    status = f"{status} {price:.2f}元"
                desc = f"换手 {turn:.1f}%，板块涨停梯队前排观察"
                stocks.append({"code": code, "name": name, "status": status, "desc": desc})
            sectors.append({
                "id": f"sec-{i}",
                "name": f"{ind}（{len(sub_df)}只涨停）",
                "tag": "活跃前排" if i == 0 else "轮动分支",
                "tone": tones[i % len(tones)],
                "catalyst": "自动统计当日涨停家数居前行业，消息催化可结合盘后新闻复盘确认。",
                "stocks": stocks,
            })

    # 8. Filter main-board 10cm, 5-30 RMB candidate anchors (no 1-to-2)
    candidates = zt_clean[
        zt_clean.apply(lambda r: is_main_board_10cm(r.get("代码", ""), r.get("名称", "")), axis=1)
    ].copy()
    if "最新价" in candidates.columns:
        candidates["最新价_num"] = pd.to_numeric(candidates["最新价"], errors="coerce")
        candidates = candidates[(candidates["最新价_num"] >= 5) & (candidates["最新价_num"] <= 30)]

    anchors = []
    if pos_tone == "green":
        if not candidates.empty and lb_col:
            r = candidates.sort_values(by=[lb_col, "成交额"], ascending=[False, False]).iloc[0]
            anchors.append({
                "role": "仅作观察（不买）",
                "name": f"{r.get('名称')}（{str(r.get('代码')).zfill(6)}）",
                "badge": f"{int(safe_float(r.get('连板数'), 1))}连板 · 温度计",
                "trigger": "只盯盘面是否出现跌停骤降至 15 家以内 + 封板率回到 65% 以上",
                "abort": "不满足修复信号前全程空仓，严禁抄底做随手单",
            })
        else:
            anchors.append({
                "role": "仅作观察（不买）",
                "name": top_name,
                "badge": "退潮风向标",
                "trigger": "等待跌停减少、量能恢复的右侧信号",
                "abort": "强制空仓挂 1 天期国债逆回购",
            })
    elif not candidates.empty:
        # High-board divergence-to-consensus candidate
        if lb_col:
            high_df = candidates[pd.to_numeric(candidates[lb_col], errors="coerce") >= 2]
            if not high_df.empty:
                r = high_df.sort_values(by=[lb_col, "换手率"], ascending=[False, False]).iloc[0]
                anchors.append({
                    "role": "首选锚点（高位分歧转一致）",
                    "name": f"{r.get('名称')}（{str(r.get('代码')).zfill(6)}）",
                    "badge": f"{int(safe_float(r.get('连板数'), 1))}连板 · {safe_float(r.get('最新价')):.2f}元",
                    "trigger": "次日竞价高开 2%–5% 且明显放量 + 9:45 前稳站分时均线之上",
                    "abort": "平开/低开 <1%、高开 >7% 顶太一致、或跌破 0 轴拉不回即放弃",
                })
        # Trend core candidate (high liquidity, moderate turnover)
        trend_df = candidates.sort_values(by="成交额", ascending=False)
        if not trend_df.empty:
            r = trend_df.iloc[0]
            t_code = str(r.get("代码")).zfill(6)
            if not any(t_code in a["name"] for a in anchors):
                anchors.append({
                    "role": "备选锚点（趋势战法）",
                    "name": f"{r.get('名称')}（{t_code}）",
                    "badge": f"容量核心 · {safe_float(r.get('最新价')):.2f}元",
                    "trigger": "早盘分歧回踩分时均线 / 5日线缩量止跌承接时低吸",
                    "abort": "跌破 5日线超 1.5% 且 14:40 收不回，或全天弱势横盘",
                })

    next_d = target_date + dt.timedelta(days=3 if target_date.weekday() == 4 else 1)
    verdict = (
        f"自动更新数据：沪深成交额 <strong>{turnover_wan:.2f} 万亿</strong>（{vol_sub}），"
        f"涨停 <strong>{zt_count}</strong> 家 / 跌停 <strong>{dt_count}</strong> 家，"
        f"封板率 <strong>{seal_rate}%</strong>，连板晋级率 <strong>{promo_rate}%</strong>。"
    )

    return {
        "label": f"{date_str}（{weekday_cn(target_date)}）",
        "nextLabel": f"{next_d.strftime('%Y-%m-%d')}（{weekday_cn(next_d)}）",
        "cycle": cycle,
        "cycleTone": cycle_tone,
        "indices": indices,
        "kpis": [
            {"label": "两市成交额", "val": f"{turnover_wan:.2f} 万亿" if turnover_wan > 0 else "--", "sub": vol_sub, "tone": "up" if turnover_wan >= 1.5 else "amber"},
            {"label": "全市场涨跌", "val": f"{up_cnt} / {down_cnt}" if total_cnt > 0 else "--", "sub": f"上涨占比 {up_pct}%" if total_cnt > 0 else "实时数据", "tone": "up" if up_cnt >= down_cnt else "down"},
            {"label": "涨停 / 跌停", "val": f"{zt_count} / {dt_count} 家", "sub": "不含 ST 及退市股", "tone": "up" if zt_count > dt_count else "down"},
            {"label": "炸板 / 封板率", "val": f"{zb_count}家 / {seal_rate}%", "sub": "东方财富涨停/炸板池口径", "tone": "up" if seal_rate >= 70 else ("amber" if seal_rate >= 60 else "down")},
            {"label": "连板最高标", "val": f"{max_lb} 连板", "sub": top_name, "tone": "up" if max_lb >= 4 else "amber"},
            {"label": "连板晋级率", "val": f"{promo_rate}%", "sub": f"连板股总数 {lb_count} 只", "tone": "up" if promo_rate >= 40 else ("amber" if promo_rate >= 25 else "down")},
        ],
        "verdict": verdict,
        "sectors": sectors,
        "strategy": {
            "mode": mode,
            "position": position,
            "posTone": pos_tone,
            "reason": reason,
            "anchors": anchors,
            "checklist": [
                "主线板块早盘竞价前排无批量大低开闷杀",
                "目标锚点竞价高开 2%–5% 且明显放量（趋势锚点看均线回踩承接）",
                "9:45 前稳站分时均价线上方，已设定 -3% ~ -4% 硬止损",
            ],
        },
        "raw": {
            "turnover_wan": turnover_wan,
            "promo_rate": promo_rate,
            "seal_rate": seal_rate,
            "up_limit": zt_count,
            "down_limit": dt_count,
            "lb_count": lb_count,
        },
    }


def main() -> int:
    data = load_existing()
    daily = data.get("daily", {})

    target = beijing_today()
    print(f"[INFO] Running update for {target.isoformat()} (Beijing time)...")

    if target.weekday() >= 5:
        print("[INFO] Weekend detected. Skipping.")
        return 0

    entry = build_entry(target, daily)
    if entry is None:
        print("[INFO] No new trading-day data available. Keeping existing data.json.")
        return 0

    daily[target.strftime("%Y-%m-%d")] = entry

    # Keep only latest MAX_DAYS sorted descending
    sorted_keys = sorted(daily.keys(), reverse=True)[:MAX_DAYS]
    trimmed = {k: daily[k] for k in sorted_keys}

    out = {
        "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST"),
        "daily": trimmed,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"[OK] Updated data.json with {target.isoformat()}. Total days stored: {len(trimmed)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
