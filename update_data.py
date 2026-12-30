#!/usr/bin/env python3
"""Fetch daily A-share short-term sentiment data via akshare and update data.json.

v2 Features:
1. 0-100 情绪温度计评分（量能 / 涨跌停比 / 封板率 / 连板晋级率 / 高度）
2. 连板天梯（4板+ / 3板 / 2板）
3. 机构龙虎榜净买入 / 净卖出 Top 5
4. 可选大模型 API 盘后催化总结（通过环境变量 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL，兼容 OpenAI 格式；未配置时自动降级为规则文本）
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

import akshare as ak
import pandas as pd
import requests

DATA_FILE = Path(__file__).parent / "data.json"
MAX_DAYS = 30


def beijing_today() -> dt.date:
    tz = dt.timezone(dt.timedelta(hours=8))
    return dt.datetime.now(tz).date()


def weekday_cn(d: dt.date) -> str:
    return ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][d.weekday()]


def is_main_board_10cm(code: str, name: str) -> bool:
    code = str(code).zfill(6)
    if "ST" in str(name).upper() or "退" in str(name):
        return False
    return code.startswith(("600", "601", "603", "605", "000", "001", "002", "003"))


def safe_float(val, default=0.0) -> float:
    try:
        if pd.isna(val):
            return default
        return float(val)
    except Exception:
        return default


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def compute_sentiment_score(
    turnover_wan: float, zt_count: int, dt_count: int, seal_rate: float, promo_rate: float, max_lb: int
) -> dict:
    """Transparent 0-100 short-term sentiment thermometer score."""
    # 量能 0-20
    if turnover_wan <= 0:
        s_vol = 8.0
    elif turnover_wan < 1.1:
        s_vol = 2.0
    elif turnover_wan < 1.5:
        s_vol = 2.0 + ((turnover_wan - 1.1) / 0.4) * 18.0
    else:
        s_vol = 20.0

    # 涨跌停比 0-25
    s_ratio = (zt_count / max(1, zt_count + dt_count)) * 25.0
    # 封板率 0-20
    s_seal = clamp((seal_rate - 40.0) / 50.0 * 20.0, 0.0, 20.0)
    # 晋级率 0-20
    s_promo = clamp(promo_rate / 60.0 * 20.0, 0.0, 20.0)
    # 最高连板高度 0-15
    s_height = clamp((max_lb - 1) / 5.0 * 15.0, 0.0, 15.0)

    total = int(round(clamp(s_vol + s_ratio + s_seal + s_promo + s_height, 0.0, 100.0)))
    if total >= 70:
        label, tone = "偏热 / 强修复", "red"
    elif total >= 50:
        label, tone = "中性 / 弱修复", "amber"
    else:
        label, tone = "偏冷 / 冰点防守", "green"

    return {
        "score": total,
        "label": label,
        "tone": tone,
        "breakdown": [
            {"name": "量能", "score": round(s_vol, 1), "max": 20},
            {"name": "涨跌停比", "score": round(s_ratio, 1), "max": 25},
            {"name": "封板率", "score": round(s_seal, 1), "max": 20},
            {"name": "晋级率", "score": round(s_promo, 1), "max": 20},
            {"name": "高度", "score": round(s_height, 1), "max": 15},
        ],
    }


def load_existing() -> dict:
    if DATA_FILE.exists():
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[WARN] Failed to load existing data.json: {e}")
    return {"updated_at": "", "daily": {}}


def fetch_indices() -> tuple[list[dict], float]:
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
        amt = safe_float(r.get("成交额")) / 1e8
        if short in ("000001", "399001"):
            turnover_sum += amt
        cards.append({"name": name, "val": f"{price:.2f}", "chg": f"{pct:+.2f}%", "up": pct >= 0})
    return cards, turnover_sum


def fetch_breadth() -> tuple[int, int]:
    try:
        df = ak.stock_zh_a_spot_em()
        pct = pd.to_numeric(df["涨跌幅"], errors="coerce")
        return int((pct > 0).sum()), int((pct < 0).sum())
    except Exception as e:
        print(f"[WARN] fetch_breadth failed: {e}")
        return 0, 0


def build_ladder(zt_clean: pd.DataFrame) -> list[dict]:
    """Group consecutive-board stocks into 4板+ / 3板 / 2板 tiers."""
    if "连板数" not in zt_clean.columns or zt_clean.empty:
        return []
    df = zt_clean.copy()
    df["_lb"] = pd.to_numeric(df["连板数"], errors="coerce").fillna(1).astype(int)
    df = df[df["_lb"] >= 2]
    if df.empty:
        return []

    tiers = []
    for lb_val, group_label in [(4, "4板及以上"), (3, "3连板"), (2, "2连板")]:
        if lb_val == 4:
            sub = df[df["_lb"] >= 4].sort_values(by=["_lb", "成交额"], ascending=[False, False])
        else:
            sub = df[df["_lb"] == lb_val].sort_values(by="成交额", ascending=False)
        if sub.empty:
            continue
        items = []
        for _, r in sub.head(8).iterrows():
            items.append({
                "name": str(r.get("名称", "")),
                "code": str(r.get("代码", "")).zfill(6),
                "board": f"{int(r['_lb'])}板",
                "tag": str(r.get("所属行业", "")),
                "turn": f"{safe_float(r.get('换手率')):.1f}%",
            })
        tiers.append({"tier": group_label, "count": len(sub), "items": items})
    return tiers


def fetch_lhb_inst(ymd: str) -> dict:
    """Fetch top 5 institutional net buy and net sell stocks."""
    result = {"buy": [], "sell": [], "net_total_wan": None}
    try:
        df = ak.stock_lhb_jgmmtj_em(start_date=ymd, end_date=ymd)
        if df is None or df.empty:
            return result
        net_col = next((c for c in df.columns if "净买额" in c or "净买入" in c), None)
        if not net_col:
            return result
        df["_net"] = pd.to_numeric(df[net_col], errors="coerce").fillna(0.0)
        # 单位转换：东方财富该接口一般为元，转万元
        max_abs = df["_net"].abs().max()
        scale = 1e4 if max_abs > 1e6 else 1.0
        df["_net_wan"] = df["_net"] / scale

        # 按代码聚合
        name_col = "名称" if "名称" in df.columns else None
        code_col = "代码" if "代码" in df.columns else None
        if not code_col or not name_col:
            return result

        agg = df.groupby([code_col, name_col], as_index=False)["_net_wan"].sum()
        result["net_total_wan"] = round(float(agg["_net_wan"].sum()), 1)

        buys = agg[agg["_net_wan"] > 0].sort_values("_net_wan", ascending=False).head(5)
        sells = agg[agg["_net_wan"] < 0].sort_values("_net_wan", ascending=True).head(5)

        result["buy"] = [
            {"code": str(r[code_col]).zfill(6), "name": str(r[name_col]), "net_wan": round(float(r["_net_wan"]), 1)}
            for _, r in buys.iterrows()
        ]
        result["sell"] = [
            {"code": str(r[code_col]).zfill(6), "name": str(r[name_col]), "net_wan": round(float(r["_net_wan"]), 1)}
            for _, r in sells.iterrows()
        ]
    except Exception as e:
        print(f"[WARN] fetch_lhb_inst failed: {e}")
    return result


def fetch_recent_news_text() -> str:
    """Pull brief Cailianshe telegraph headlines for optional LLM catalyst summary."""
    try:
        df = ak.stock_info_global_cls(symbol="全部")
        if df is None or df.empty:
            return ""
        col = "内容" if "内容" in df.columns else df.columns[-1]
        lines = [str(x)[:140] for x in df[col].head(20).tolist()]
        return "\n".join(f"- {l}" for l in lines if l.strip())
    except Exception as e:
        print(f"[WARN] fetch_recent_news_text failed: {e}")
        return ""


def summarize_with_llm(date_str: str, sectors: list[dict], sentiment: dict, news_text: str) -> dict | None:
    """Optional OpenAI-compatible LLM catalyst summary (requires LLM_API_KEY)."""
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    if not api_key:
        return None
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/")
    model = os.environ.get("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"

    sector_names = [s["name"] for s in sectors]
    prompt = (
        f"你是A股短线复盘助手。今天是 {date_str}，情绪评分 {sentiment['score']}/100（{sentiment['label']}）。\n"
        f"当日涨停居前板块：{', '.join(sector_names)}。\n"
        f"近期财联社快讯摘录：\n{news_text or '暂无快讯'}\n\n"
        "请只返回严格 JSON（不要 markdown 代码块），格式如下：\n"
        '{"verdict": "一句话总结当日市场情绪与核心矛盾（40字内）", '
        '"catalysts": {"板块名": "一句话说明盘后催化原因（35字内，若快讯无提及则填存量资金轮动观察）"}}'
    )
    try:
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "max_tokens": 400,
            },
            timeout=25,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = content.strip("`").replace("json\n", "", 1).strip()
        parsed = json.loads(content)
        print("[OK] LLM catalyst summary generated.")
        return parsed
    except Exception as e:
        print(f"[WARN] LLM summary failed (gracefully falling back to rule mode): {e}")
        return None


def build_entry(target_date: dt.date, existing_daily: dict) -> dict | None:
    date_str = target_date.strftime("%Y-%m-%d")
    ymd = target_date.strftime("%Y%m%d")

    zt_df = ak.stock_zt_pool_em(date=ymd)
    if zt_df is None or zt_df.empty:
        print(f"[INFO] No limit-up data for {date_str}.")
        return None

    if "名称" in zt_df.columns:
        zt_clean = zt_df[~zt_df["名称"].astype(str).str.upper().str.contains("ST|退", regex=True)].copy()
    else:
        zt_clean = zt_df.copy()

    zt_count = len(zt_clean)

    try:
        zb_df = ak.stock_zt_pool_zbgc_em(date=ymd)
        zb_count = len(zb_df) if zb_df is not None else 0
    except Exception:
        zb_count = 0

    try:
        dt_df = ak.stock_zt_pool_dtgc_em(date=ymd)
        dt_count = len(dt_df) if dt_df is not None else 0
    except Exception:
        dt_count = 0

    seal_rate = round((zt_count / (zt_count + zb_count)) * 100, 1) if (zt_count + zb_count) > 0 else 0.0

    lb_col = "连板数" if "连板数" in zt_clean.columns else None
    max_lb = int(pd.to_numeric(zt_clean[lb_col], errors="coerce").max()) if lb_col and zt_count > 0 else 1
    lb_df = zt_clean[pd.to_numeric(zt_clean[lb_col], errors="coerce") >= 2] if lb_col else pd.DataFrame()
    lb_count = len(lb_df)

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

    top_name = "--"
    if lb_col and zt_count > 0:
        top_row = zt_clean.sort_values(by=lb_col, ascending=False).iloc[0]
        top_name = f"{top_row.get('名称', '--')} ({max_lb}连板)"

    try:
        indices, turnover_yi = fetch_indices()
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

    sentiment = compute_sentiment_score(turnover_wan, zt_count, dt_count, seal_rate, promo_rate, max_lb)
    ladder = build_ladder(zt_clean)
    lhb_inst = fetch_lhb_inst(ymd)

    # Rule-based strategy switch
    if promo_rate < 25 or seal_rate < 60 or dt_count >= zt_count or down_cnt > 4000:
        cycle = "冰点退潮 · 强分歧防守期"
        cycle_tone = "green"
        mode = "强制空仓 · 挂 1 天期国债逆回购"
        position = "0%（空仓防守）"
        pos_tone = "green"
        reason = (
            f"情绪分 {sentiment['score']}/100，封板率 {seal_rate}%、晋级率 {promo_rate}%、跌停 {dt_count} 家 vs 涨停 {zt_count} 家。"
            "今日无合格趋势低吸或高位分歧转一致买点，勿做随手单。"
        )
    elif turnover_wan >= 1.5 and max_lb >= 4 and promo_rate >= 40:
        cycle = "放量强修复 · 主升博弈期"
        cycle_tone = "red"
        mode = "高位分歧转一致 / 主线趋势核心重仓"
        position = "重仓单吊（80%–100%）"
        pos_tone = "red"
        reason = (
            f"情绪分 {sentiment['score']}/100，成交额站稳 {turnover_wan:.2f} 万亿、连板高度 {max_lb} 板、晋级率 {promo_rate}%，"
            "情绪与量能共振，严守 -3% ~ -4% 硬止损。"
        )
    else:
        cycle = "地量弱修复 · 主线局部轮动"
        cycle_tone = "amber"
        mode = "趋势低吸主线中军 / 高位分歧转一致"
        position = "半仓以内（≤50%）"
        pos_tone = "amber"
        reason = (
            f"情绪分 {sentiment['score']}/100，成交额 {turnover_wan:.2f} 万亿（不足 1.5 万亿），封板率 {seal_rate}%，"
            "适合半仓试错前排核心，若早盘闷杀切回空仓挂逆回购。"
        )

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
                stocks.append({"code": code, "name": name, "status": status, "desc": f"换手 {turn:.1f}%，板块梯队前排观察"})
            sectors.append({
                "id": f"sec-{i}",
                "name": f"{ind}（{len(sub_df)}只涨停）",
                "tag": "活跃前排" if i == 0 else "轮动分支",
                "tone": tones[i % len(tones)],
                "catalyst": "自动统计当日涨停家数居前行业（配置 LLM_API_KEY 后可自动生成新闻催化）。",
                "stocks": stocks,
            })

    # Optional LLM catalyst summary
    llm_enabled = False
    llm_res = None
    if os.environ.get("LLM_API_KEY", "").strip():
        news_text = fetch_recent_news_text()
        llm_res = summarize_with_llm(date_str, sectors, sentiment, news_text)
        if llm_res:
            llm_enabled = True
            cat_map = llm_res.get("catalysts", {}) if isinstance(llm_res, dict) else {}
            for sec in sectors:
                for k, v in cat_map.items():
                    if k in sec["name"] or sec["name"].split("（")[0] in k:
                        sec["catalyst"] = f"AI催化：{v}"
                        break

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
                "trigger": "只盯盘面跌停是否骤降至 15 家以内 + 封板率回到 65% 以上",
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
        llm_res.get("verdict")
        if (llm_res and llm_res.get("verdict"))
        else (
            f"自动更新数据：沪深成交额 <strong>{turnover_wan:.2f} 万亿</strong>（{vol_sub}），"
            f"涨停 <strong>{zt_count}</strong> 家 / 跌停 <strong>{dt_count}</strong> 家，"
            f"封板率 <strong>{seal_rate}%</strong>，连板晋级率 <strong>{promo_rate}%</strong>。"
        )
    )

    return {
        "label": f"{date_str}（{weekday_cn(target_date)}）",
        "nextLabel": f"{next_d.strftime('%Y-%m-%d')}（{weekday_cn(next_d)}）",
        "cycle": cycle,
        "cycleTone": cycle_tone,
        "sentiment": sentiment,
        "ai_mode": llm_enabled,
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
        "ladder": ladder,
        "lhb_inst": lhb_inst,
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
            "sentiment_score": sentiment["score"],
        },
    }


def main() -> int:
    data = load_existing()
    daily = data.get("daily", {})

    target = beijing_today()
    print(f"[INFO] Running update v2 for {target.isoformat()} (Beijing time)...")

    if target.weekday() >= 5:
        print("[INFO] Weekend detected. Skipping.")
        return 0

    entry = build_entry(target, daily)
    if entry is None:
        print("[INFO] No new trading-day data available. Keeping existing data.json.")
        return 0

    daily[target.strftime("%Y-%m-%d")] = entry
    sorted_keys = sorted(daily.keys(), reverse=True)[:MAX_DAYS]
    trimmed = {k: daily[k] for k in sorted_keys}

    out = {
        "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST"),
        "daily": trimmed,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"[OK] Updated data.json with {target.isoformat()} (score={entry['sentiment']['score']}, llm={entry['ai_mode']}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
