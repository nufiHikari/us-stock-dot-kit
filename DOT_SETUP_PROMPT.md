# ChatGPT Dot 一键部署与使用指南

本指南提供可以直接复制发给 **ChatGPT Dot** 的提示词，帮你把 `us-stock-dot-kit`（美股 TradingView 替代套件）部署到 Dot 的云端电脑中，并配置定时预警和日常看盘指令。

---

## 第一步：上传并让 Dot 一键部署（复制发给你的 Dot）

先把生成的 `us-stock-dot-kit.zip` 上传给你的 ChatGPT Dot（或放到你的 GitHub 仓库让 Dot 拉取），然后发送下面这段提示词：

```text
请解压我上传的 us-stock-dot-kit.zip（或进入项目目录），先阅读其中的 SKILL.md，然后完成以下部署：
1. 在你的云端电脑中安装这个 Python 工具包（使用 pip install -e . 或 uv sync）；
2. 运行 `tvdot alert init` 初始化默认预警规则，并执行 `tvdot analyze NVDA --chart --out outputs/` 验证数据抓取、多周期分析与 K 线图生成是否正常；
3. 把 SKILL.md 记为我专属的美股看盘工作流技能；
4. 完成后把 NVDA 的分析摘要和生成的 PNG K 线图发给我确认。
```

---

## 第二步：配置美股定时预警与开收盘播报（复制发给你的 Dot）

部署验证成功后，发送下面这段提示词给 Dot，让它创建 24/7 云端定时任务（自动按美东时间运行）：

```text
请基于 us-stock-dot-kit 为我设置以下美股定时任务（按美东时间 America/New_York 工作日执行）：

1. 盘前扫盘（美东周一至周五 09:00）：
   运行 `tvdot screen --universe us_top50 --strategy bb_squeeze` 和 `tvdot screen --universe mag7 --strategy all`，给我一份简短的盘前关注清单（重点看多空评分和布林带收口标的）。

2. 盘中监控预警（美东周一至周五 09:30–16:00，每 30 分钟一次）：
   运行 `tvdot alert check --config alerts.json --chart --out outputs/`。
   规则：如果输出为 `NO_ALERTS_TRIGGERED`，保持静默不要打扰我；只有真正触发规则时，才把触发原因、最新报价、评分以及生成的 PNG K 线图发给我。

3. 收盘复盘（美东周一至周五 16:15）：
   运行 `tvdot analyze SPY --chart` 和 `tvdot analyze QQQ --chart`，再跑一遍 `tvdot screen --universe us_top50 --strategy high_momentum --top 10`，给我发一份当日美股收盘技术面总结。
```

---

## 第三步：日常看盘常用指令示例

平时你可以直接用自然语言指挥 Dot：

- **画图 + 指标**：`帮我用 tvdot 画出 TSLA 最近 6 个月的日线图，叠加 EMA20、EMA50、SMA200、布林带和 SuperTrend，附图显示 RSI 和 MACD，顺便生成可交互的 Lightweight Charts HTML。`
- **自定义选股**：`帮我在 us_top50 里用 tvdot screen 筛选 RSI < 35 且成交量比 VOL_RATIO > 1.5 且股价在 SMA200 上方的股票。`
- **新增预警**：`给 alerts.json 加一条预警：当 NVDA 日线 RSI 低于 32 或触发 MACD 金叉时通知我。`
- **策略回测与参数优化**：`用 tvdot backtest 对 NVDA 跑一下最近 2 年的 supertrend 和 ema_cross（开启参数优化）回测，把回测对比指标和收益曲线图发给我。`
- **Agent 辅助看盘**：`用 tvdot analyze 对 AMD 做周线/日线/小时线三周期共振分析并画图，结合关键支撑压力位和 ATR 止损位给我做交易剧本推演。`

---

## 第四步（可选）：接入 ChatGPT Connectors（官方托管 MCP + 自建远程 HTTPS MCP）

如果你希望除了 Dot 云端电脑本地跑 CLI 外，还能在普通 ChatGPT 对话和 Dot 的 **Customize → Plugins / Connectors** 中直接挂载远程 MCP：

### A. 清单中可直接添加的官方托管 MCP（零服务器维护）
在 ChatGPT **Settings → Developer Mode → Connectors → Add Custom Connector** 中添加：
- **Twelve Data MCP**（美股实时行情与指标）：`https://mcp.twelvedata.com/mcp`
- **Alpha Vantage MCP**（美股序列与 50+ 指标）：`https://mcp.alphavantage.co/mcp`

### B. 将本套件部署为专属远程 HTTPS MCP
本项目自带 `tvdot/mcp_server.py` 与 `Dockerfile`，可一键部署到 Railway / Render / Fly.io 或你自己的 VPS：
```bash
pip install -e ".[mcp]"
export MCP_AUTH_TOKEN="替换为你的随机强密码"
python -m tvdot.mcp_server --transport streamable-http --host 0.0.0.0 --port 8000
```
部署拿到公网 HTTPS 地址后（例如 `https://your-app.up.railway.app/mcp`），在 ChatGPT Custom Connector 填入该 URL（并配置 Bearer Token），即可在所有对话与 Dot 中直接调用 `us_stock_analyze`、`us_stock_screen`、`us_stock_backtest`、`us_stock_check_alerts` 等工具。
