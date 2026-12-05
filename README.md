# 🎯 美股指数定投决策助手 (US Stock Investment Decision Assistant)

> 不是只告诉你市场怎么样，而是把多因子估值、恐慌情绪与 20 年真实日线回测直接翻译成——**今天该加仓、持有、还是减仓**。

## ✨ 核心功能

- **📋 今日决策总览**：多因子加权综合评分（0–100）、SVG 动态指针仪表盘、7 大权威指标实时翻译，以及 **S&P 500 / 纳指 100 双指数 60 日 200MA 交互走势图**（含五档偏离判定标尺、极值/均值摘要、十字准星与点击锁定对比）。
- **🧮 操作与定投模拟**：输入操作与金额，对比未来 6 个月 / 1 年期独立胜率、P10–P90 收益分布，以及「今天一次性买入 vs 分 6 个月定投」回测对比（实盘模式直连 2005 至今真实日线回测引擎）。
- **📐 建仓与风控工具链**：金字塔左侧分批挂单规划、动态倍率智能定投、10 题情绪护栏冷静期、账户压力测试与个人仓位诊断。
- **🇨🇳 QDII 防坑与通道指南**：四档科学溢价阈值（`<1% / 1~3% / 3~5% / >5%`）、结合场外限购状态的实时溢价率速算器，以及场内跨公司比价/多联接拆单/港美股替代方案。
- **📓 决策日志与成本线联动**：本地浏览器（`localStorage`）持久化记录买卖流水，自动汇总加权平均成本并绘制到首页 200MA 走势图上；所有个人数据仅留在本地设备，**零隐私上传**。
- **🎛️ 周期沙盒与决策备忘录**：支持危机历史一键推演（2020 熔断 / 2022 加息底 / 2021 牛顶）、股债金全天候配置与 Markdown/PDF 投资备忘录导出。

---

## 🌐 在线访问与云端每日自动更新（GitHub Pages + Actions）

本项目为纯静态前端（`index.html`）+ 轻量数据文件（`market_data.json`）：

1. 在仓库 **Settings → Pages → Build and deployment** 中将 Source 设为 **GitHub Actions**（工作流已内置自动构建与显式部署，并会在部署后自动核对公网 `market_data.json`）。
2. 内置工作流 [`.github/workflows/daily-sync.yml`](./.github/workflows/daily-sync.yml) 会在每个美股交易日收盘后（**UTC 周一至周五 21:35 = 北京时间周二至周六 05:35**）自动运行 `sync_market_data.py` 更新 `market_data.json`、推送到 `main` 并立即部署最新 GitHub Pages（也可在 Actions 页面手动触发 `workflow_dispatch`）。

### 可选：配置云端极值推送（飞书 / 钉钉 / 企业微信 / Telegram）

在仓库 **Settings → Secrets and variables → Actions** 中添加 Secrets，触发极值条件（综合得分 ≤ 25 或 ≥ 75、VIX ≥ 30、200MA 偏离 ≤ -8%）时会自动发送通知：

| Secret 名称 | 必填 | 说明 |
| :--- | :--- | :--- |
| `WEBHOOK_URL` | 是（启用推送时） | 飞书 / 钉钉 / 企业微信机器人 Webhook URL，或 Telegram `sendMessage` URL |
| `WEBHOOK_CHANNEL` | 否 | 可选指定 `feishu` / `dingtalk` / `wecom` / `telegram` / `generic`，默认自动识别 |

---

## 💻 本地一键运行（支持网页端实时拉取最新收盘）

```bash
pip install -r requirements.txt
python run_dashboard.py
```

Windows 用户也可直接双击 `启动美股决策看板.bat`。启动后访问 `http://127.0.0.1:8088`，点击页面右上角 **⚡ 同步最新实盘数据** 即可通过本地 `POST /api/sync` 接口实时重抓 Yahoo Finance 与 CNN 最新数据。

---

> ⚠️ **免责声明**：本工具仅用于量化指标可视化与投资纪律辅助，不构成任何投资建议；历史回测统计不代表未来表现，请结合自身风险承受能力独立决策。
