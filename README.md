# A股短线复盘与单吊决策看板（GitHub 自动更新 v3 版）

## v3 新增功能（在 v2 基础上）
1. **真情绪领先指标**（卡片一内）：`update_data.py` 自动计算 **昨日涨停股今日平均溢价率**、**昨日炸板股今日平均涨跌幅**、**昨日高标核按钮数量（跌超 -7%）**，并将昨日涨停溢价纳入 0–100 情绪温度计动态加减分（±6 分）。
2. **「最近情绪周期色带」**（「情绪趋势」页顶部）：按最近 14 个交易日渲染红/黄/绿色块，并自动统计 **当前已连续 X 天处于「冰点 / 弱修复 / 强修复」**。
3. **自动重试与容错加固**：所有 `akshare` 抓取接口加入指数退避重试（3 次）与单模块优雅降级，防止 GitHub 海外节点偶发超时导致整日更新失败。
4. **AI 升级为「明日竞价剧本推演」**（卡片三内）：未配置 API Key 时显示规则版高开/平开/低开三套剧本；在 GitHub Secrets 配置 `LLM_API_KEY` 后，结合领先指标、机构龙虎榜净买卖、连板天梯与盘后快讯自动生成定制化明日竞价应对剧本。

## 从 v2 升级到 v3 怎么更新？
只需要把这 **3 个文件** 上传覆盖到你的 `gxszz/ashare-dashboard` 仓库即可：
1. `index.html`
2. `update_data.py`
3. `data.json`（已兼容 v3 字段；下次 Actions 自动运行后会自动填上实时领先指标）

## 可选：开启 AI 剧本推演
在仓库 `Settings → Secrets and variables → Actions → New repository secret` 添加：
- `LLM_API_KEY`（必填）：DeepSeek / 通义千问 / Kimi 等 OpenAI 兼容接口 Key
- `LLM_BASE_URL`（可选）：默认 `https://api.deepseek.com/v1`
- `LLM_MODEL`（可选）：默认 `deepseek-chat`

*本项目仅供个人短线复盘纪律参考，不构成任何投资建议。*
