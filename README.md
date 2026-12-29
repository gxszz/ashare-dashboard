# A股短线复盘与单吊决策看板（GitHub 自动更新版）

部署一次后，**每个工作日北京时间 17:30 左右**，GitHub Actions 会自动拉取最新 A 股收盘数据并更新 `data.json`，手机和电脑直接打开同一个网址就能看（无需电脑一直开机）。

## 文件说明
- `index.html`：看板网页（自动读取同目录的 `data.json`）
- `data.json`：已内置 `2026-12-21` 至 `2026-12-29` 的 7 日真实数据作为初始种子
- `update_data.py`：自动更新脚本（基于免费 `akshare` 库，内置「趋势 / 高位分歧转一致 / 强制空仓」战法开关，不含一进二）
- `requirements.txt`：Python 依赖清单
- `.github/workflows/update.yml`：GitHub Actions 定时任务配置

## 5 步部署指南（零基础照着点）

1. **新建 GitHub 仓库**
   - 登录 [GitHub](https://github.com) → 点右上角 `+` → `New repository`
   - 填一个名字（例如 `ashare-dashboard`），选 **Public（公开）**（免费版 Pages 需要公开仓库），点 `Create repository`

2. **上传文件**
   - 把解压后的所有文件上传到该仓库根目录（注意 `.github/workflows/update.yml` 隐藏文件夹也要一起传上；如果在网页端上传看不到 `.github`，就先点 `Add file` → `Create new file`，文件名直接输入 `.github/workflows/update.yml`，再把内容粘进去提交）

3. **开启 Actions 写入权限**
   - 进入仓库 `Settings` → 左侧 `Actions` → `General`
   - 拉到最底部 `Workflow permissions`，选择 **`Read and write permissions`**，点 `Save`

4. **开启 GitHub Pages（生成手机/电脑专属网址）**
   - 进入仓库 `Settings` → 左侧 `Pages`
   - `Branch` 选择 `main`，目录保持 `/ (root)`，点 `Save`
   - 等 1–2 分钟刷新页面，顶部会出现你的专属网址：`https://<你的用户名>.github.io/ashare-dashboard/`
   - 用手机浏览器打开这个网址，点“添加到主屏幕”，就跟 App 一样了

5. **手动跑一次测试**
   - 进入仓库 `Actions` → 左侧点 `Update A-Share Dashboard Data` → 右侧点 `Run workflow`
   - 看到绿勾就说明配置成功，以后每个工作日 17:30 左右会自动更新（遇节假日/周末会自动跳过，不清空历史数据）

## 提示
- 看板里的硬数据（指数、成交额、涨跌停、炸板/封板率、连板高度、晋级率、战法开关）全自动更新；
- 盘后具体新闻催化仍可结合你每天晚上的文字推送卡片一起看；
- 本项目仅供个人短线复盘纪律参考，不构成任何投资建议。
