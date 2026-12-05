# 美股指数定投决策助手 — 项目交接文档 (HANDOFF)

> 本文档用于将本项目完整上下文无缝交接给下一个 Agent 继续开发或维护。

## 1. 核心文件清单（全部位于项目根目录 `./`）

| 文件路径 | 作用 |
| :--- | :--- |
| `./investment-decision-assistant.html` | **核心单文件前端看板**（暗色/浅色主题、13 个决策模块、SVG 仪表盘与 200MA 走势图、localStorage 日志） |
| `./index.html` | `investment-decision-assistant.html` 的镜像副本（供本地 HTTP 根目录与 GitHub Pages 访问） |
| `./sync_market_data.py` | **Python 实盘同步与 20 年回测引擎**（抓取 Yahoo Finance 美股/QDII ETF/汇率、拉取 CNN 官方实时 API、运行 2005 至今真实日线回测、导出 JSON、支持 `--webhook`/`--channel`/`--alert-only`/`--dry-run-webhook`） |
| `./market_data.json` | `sync_market_data.py` 生成的最新实盘行情（含 `nasdaq_200ma` 与完整 60 日 `history60d` / `history60d_nasdaq` 序列、20 年真实回测 `mdd`/`dd` 统计） |
| `./run_dashboard.py` | 本地一键启动脚本（默认同步数据后在 `http://127.0.0.1:8088` 启动多线程服务并支持自动端口回退、`POST /api/sync` 实时重抓接口与 `--port`/`--no-sync`/`--no-browser`） |
| `./启动美股决策看板.bat` | Windows 双击启动入口 |
| `./.github/workflows/daily-sync.yml` | GitHub Actions 每日美股收盘自动同步与 Webhook 极值推送工作流 |

## 2. 技术栈与核心机制

- **前端**：纯单文件 HTML + 原生 ES6 JS + Tailwind CDN (`gstatic.com/antigravity/web/dev/tailwindcss.min.js`) + 完整内置 `:root` CSS 变量主题（支持无网络/独立浏览器完美渲染）。
- **多因子综合评分模型**（`0 = 极度恐慌/强烈加仓`，`100 = 极度贪婪/强烈减仓`）：
  - 加权因子：VIX (17%) + CNN Fear & Greed (18%) + 标普/纳指双前瞻 P/E (20%) + Shiller CAPE (15%) + Buffett 指标 (14%) + 200MA 偏离度 (16%)。
- **双模回测切换 (`getDist`)**：
  - 实盘模式：直接读取 `market_data.json` 中由 `compute_real_backtest()` 计算的 `2005-01-01` 至今真实日线匹配统计（含标普 500 与纳指 100 各自独立的 6 个月/1 年期胜率、P10–P90 分布、Top 5 独立历史相似日期）。
  - 沙盒模式：用户在「🎛️ 周期沙盒」手动拖动滑块推演时，自动切换为 `HIST_SP500` / `HIST_NASDAQ` 全区间查找表。
- **决策日志 ↔ 持仓成本与仓位诊断联动**：
  - `computeJournalPortfolio()` 按时间回放 `us_invest_journal_v1` 中的加仓/减仓记录（支持选填自定义成交点位 `execPrice`），计算标普 500 / 纳指 100 / 股债金组合的剩余本金、加权平均成本、当前市值与浮盈亏。
  - 在「📈 S&P 500 走势图 (`renderSP200Chart`)」上自动绘制紫色虚线「我的持仓平均成本线」，并支持在「📓 决策日志」与「🏥 仓位诊断」间一键同步真实仓位 (`syncJournalToPortfolio`)。

## 3. 已知环境约束与避坑指南（重要）

1. **网络访问**：`yfinance` 和外部请求必须在不限制网络的环境下运行（若在沙盒中需开启 `BypassSandbox: true`）。
2. **CNN Fear & Greed API**：`sync_market_data.py` 优先尝试拉取 CNN 官方实时 API（2026-12-04 核验为 `47` / 中性），在网络或反爬受限时自动回退到带日期标注的核验基准值。
3. **破损 Ticker**：`^TNX`（10年期美债收益率）在 `yfinance` 中不可用，当前采用静态基准 `4.40%`；`10Y-2Y` 利差使用 FRED `T10Y2Y` 核验值（2026-12-04 为 `0.22%`）。
4. **前端语法校验**：每次修改 `investment-decision-assistant.html` 后，务必用以下 Node 命令验证 `<script>` 无语法错误，并同步覆盖 `./index.html`：
   ```powershell
   node -e "const fs=require('fs');const c=fs.readFileSync('./investment-decision-assistant.html','utf8');new Function(c.split('<script>')[1].split('</script>')[0]);console.log('JS_SYNTAX_OK');"
   ```

## 4. 建议的下一步迭代方向

1. **~~打通「决策日志 ↔ 真实持仓成本线」~~（已完成）**：已实现加权平均成本回放、200MA 走势图个人成本线绘制及「仓位诊断」一键同步与安全垫核对。
2. **极值无人值守推送**：结合 GitHub Actions 或 Windows 任务计划程序每天美股收盘后静默运行 `python sync_market_data.py --webhook <URL> --alert-only`，配置飞书/钉钉/Telegram 通知。
