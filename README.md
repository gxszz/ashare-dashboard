# A股短线复盘与单吊决策看板（GitHub 自动更新 v2 版）

## v2 新增功能
1. **顶部「情绪温度计」（0–100 分）**：按量能（20）、涨跌停比（25）、封板率（20）、连板晋级率（20）、高度（15）自动打分，配 `<50` 绿灯防守 / `50–69` 黄灯弱修复 / `≥70` 红灯强修复，同时在「情绪趋势」标签页新增情绪分折线图。
2. **「连板天梯」+「机构龙虎榜 Top 5」**：每日自动统计 4板+ / 3板 / 2板梯队及机构净买入/卖出前五。
3. **可选 AI 盘后催化自动总结**：通过 GitHub Secrets 配置大模型 API Key（兼容任何 OpenAI 格式接口，如 DeepSeek / 通义千问 / Kimi），未配置时自动降级为规则模式，不影响运行。
4. 已将 Actions 升级到 `checkout@v5` 与 `setup-python@v6`，消除 Node.js 20 弃用提醒。

## 怎么把你的现有仓库升级到 v2？
只需要替换这 **4 个文件**（覆盖原文件提交即可）：
1. `index.html`
2. `data.json`（已内置 12-21 至 12-29 共 7 日真实数据及情绪评分、12-28/12-29 天梯与机构榜）
3. `update_data.py`
4. `.github/workflows/update.yml`

## 可选：开启 AI 盘后催化总结（Feature #5）
1. 进入你的仓库 `Settings → Secrets and variables → Actions → New repository secret`
2. 添加以下变量（只需要填第一个就能跑，后两个默认用 DeepSeek）：
   - `LLM_API_KEY`：你的 API Key
   - `LLM_BASE_URL`（可选）：默认 `https://api.deepseek.com/v1`（也可填其他 OpenAI 兼容接口地址）
   - `LLM_MODEL`（可选）：默认 `deepseek-chat`
3. 去 `Actions` 手动点一次 `Run workflow` 测试，网页顶部会出现 **`AI 催化已启用`** 徽章。

*本项目仅供个人短线复盘纪律参考，不构成任何投资建议。*
