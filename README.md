<p align="center">
  <img width="1200" alt="PanPulse（盘脉）· A 股复盘与交易决策工作台" src="docs/assets/readme/banner.png" />
</p>

<p align="left">
  <a href="https://panghu1638.github.io/PanPulse/"><img src="https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-dc2626?style=flat-square&logo=githubpages&logoColor=white" alt="Live Demo" /></a>
  <a href="https://github.com/panghu1638/PanPulse/actions/workflows/ci.yml"><img src="https://github.com/panghu1638/PanPulse/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/panghu1638/PanPulse/actions/workflows/deploy-demo.yml"><img src="https://github.com/panghu1638/PanPulse/actions/workflows/deploy-demo.yml/badge.svg" alt="Deploy Demo" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Next.js-16-000000?style=flat-square&logo=nextdotjs&logoColor=white" alt="Next.js" />
  <img src="https://img.shields.io/badge/SQLite-Local%20First-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite" />
</p>

## 项目简介

**PanPulse（盘脉 · A 股复盘与交易决策工作台）** 是一套本地优先的 A 股盘面研究、盘中观察与盘后复盘系统。它将完整的交易决策闭环收敛到一个 Web 工作台中：

**市场环境与涨跌宽度 → 盘面判词与主线强弱 → 盘中节奏与自选盯单 → 个股分时 / 日K / 量价 → 交易逻辑与反证 → IF-THEN 预案与风控纪律。**

所有复盘记录、风控参数和观察池均保存在本地 SQLite 数据库中，默认免 Token 开箱即用（基于公开行情源），也支持按需接入 Tushare Pro 与 OpenAI 兼容模型做进阶增强。系统仅用于个人研究与复盘记录，**不连接任何券商实盘接口，也不触及真实资金**。

---

## 在线演示

👉 **<https://panghu1638.github.io/PanPulse/>**

> **合规与免责声明**：本仓库及在线演示页面仅用于个人学习研究、交易纪律复盘和界面展示，不构成任何证券、期货投资咨询、投资建议、荐股服务或买卖依据；不承诺收益，不代客理财，不收取任何费用。在线演示站采用**纯静态只读脱敏快照**托管于 GitHub Pages，内置复盘文案与仓位均为虚构教学示例。

---

## 功能预览

点击下方任意截图或动图，即可直接打开对应的在线演示页面交互体验。

### 工作台全景导览（交互动图）

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/">
    <img width="1200" alt="工作台全景交互演示：在盘面总览、个股复盘与财经快讯之间切换浏览" src="docs/assets/readme/workbench-tour.gif" />
  </a>
</p>

<p align="center"><sub>一套统一导航串联盘面总览、盘中节奏、盘中盯单、个股复盘、选股跟踪、打新底仓与财经快讯七大模块。</sub></p>

### 盘面总览与大盘判词

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/">
    <img width="1200" alt="盘面总览与大盘判词界面：展示情绪相位判词、仓位门槛、今日作战单与盘面数据" src="docs/assets/readme/market-overview.png" />
  </a>
</p>

<p align="center"><sub>汇总市场情绪相位、仓位门槛、做/不做纪律清单、涨停梯队、主线决策与龙虎榜入口，帮助盘后先定大势再看个股。</sub></p>

### 个股复盘 · 分时 / 日 K 与交易纪律

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/?view=today&symbol=300750">
    <img width="1200" alt="个股复盘工作区：分时红绿量能图、日K主图、交易纪律校验与持仓风控四件事" src="docs/assets/readme/stock-kline.png" />
  </a>
</p>

<p align="center"><sub>同屏联动分时博弈曲线、日 K 量价结构与交易纪律卡，自动测算单票仓位上限、防守价与预计止损金额。</sub></p>

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/?view=today&symbol=300750">
    <img width="1200" alt="个股复盘多标的切换动图：在复盘池示例标的间切换查看K线与决策预案" src="docs/assets/readme/stock-review-flow.gif" />
  </a>
</p>

<p align="center"><sub>支持复盘池标的快速切换，联动展示逻辑依据、反证条件、强/平/弱三态 IF-THEN 次日预案。</sub></p>

### 市场风控状态与每日备忘

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/?view=today">
    <img width="1200" alt="市场风控状态、今日备忘录与次日交易建议驾驶舱" src="docs/assets/readme/stock-review.png" />
  </a>
</p>

<p align="center"><sub>将市场阶段风控、今日复盘备忘与次日行动清单并排呈现，新开仓受纪律闸门统一约束。</sub></p>

### 盘中盯单与板块龙头雷达

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/watch/">
    <img width="1200" alt="盘中盯单界面：自选股实时量比委比主力净流入与当日板块龙头封单排行" src="docs/assets/readme/watchlist-monitor.png" />
  </a>
</p>

<p align="center"><sub>监控自选标的的涨幅、均差、量比、委比、主力净流入与信号灯，并同步聚合当日领涨板块龙头与封单强度。</sub></p>

### 盘中节奏全景

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/intraday/">
    <img width="1200" alt="盘中节奏全景：三大指数分时微缩曲线、涨跌停炸板率、连板高度与盘中纪律" src="docs/assets/readme/intraday-rhythm.png" />
  </a>
</p>

<p align="center"><sub>集中追踪上证/深证/创业板分时走势、涨停/炸板/跌停情绪温度、连板梯队与盘中操作纪律。</sub></p>

### 财经快讯与今日线索

<p align="center">
  <a href="https://panghu1638.github.io/PanPulse/?view=news">
    <img width="1200" alt="财经快讯故事章节流与今日线索聚合筛选" src="docs/assets/readme/realtime-news.png" />
  </a>
</p>

<p align="center"><sub>按主题线索聚合重点电报快讯，支持按时间窗、故事章节 / 电报流视图切换与关键词即时检索。</sub></p>

---

## 核心页面与能力

| 模块 | 路由 | 核心能力 | 数据依赖 |
|---|---|---|---|
| **盘面总览** | `/` | 大盘情绪判词、涨跌宽度、涨停梯队、主线决策与龙虎榜 | 免 Token 可用基础版；历史归档/深度资金流可选 Tushare |
| **盘中节奏** | `/intraday` | 三大指数分时、涨停/炸板/跌停温度、竞价环境与盘中纪律 | 免费公开行情源（腾讯 / 东财 / 同花顺） |
| **盘中盯单** | `/watch` | 自选股实时资金与信号灯、板块龙头封单监控、告警规则 | 免费公开行情源；可选飞书 Webhook 推送 |
| **个股复盘** | `/?view=today` | 分时/日K量价、复盘池、持仓风控、逻辑反证与 IF-THEN 预案 | 免 Token 开箱即用；数据存本地 SQLite |
| **选股跟踪** | `/?view=screener` | 多策略选股器管理、收益归因与风格路由 | 历史回测/批量归档推荐配置 Tushare Pro |
| **打新底仓** | `/?view=dxc` | 底仓观察清单与波动状态跟踪 | 免 Token 基础查看；全量刷新可选 Tushare |
| **财经快讯** | `/?view=news` | 多源财经电报聚合、主题线索归纳与关键词检索 | 免 Token 开箱即用 |

---

## 数据源说明（免 Token 可用 + 可选 Tushare）

### 1. 默认开箱即用（无需 Tushare Token）
未配置 `TUSHARE_TOKEN` 时后端可直接启动，以下核心链路自动使用免费公开行情源：
- **股票与 ETF 搜索**：腾讯 `smartbox` / 公开代码表
- **个股与 ETF 行情**：最新交易日实时/收盘快照（开高低收、涨跌幅、成交量/额、换手率、PE/PB、总市值/流通市值）；历史日期自动回落免费日 K 数据
- **前复权日 K 线 / 指数日线 / 当日分时**：东方财富 `push2his` + 腾讯 `ifzq` 双源兜底
- **当日大盘总览**：全市场涨跌分布、成交额、涨跌停池及上证/风格指数强弱

### 2. 可选增强能力（需用户自行配置 `TUSHARE_TOKEN`）
由于免费公开接口通常不提供**任意历史日期的全市场横截面打包接口**与部分专有统计数据，以下高级/历史批量能力需使用 Tushare Pro：
- **历史全市场回测 / 历史任意日期截面选股与归档**
- **历史多日全市场资金流、ETF 份额变化（`fund_share`）、龙虎榜历史归档、两融杠杆序列**
- **当免费接口不可用时的个股资金流备源**

如需启用上述完整能力，请自行前往 [Tushare Pro](https://tushare.pro/) 注册账号并按接口积分要求准备/充值积分，将 Token 填入 `backend/.env`：

```dotenv
TUSHARE_TOKEN=你的_tushare_token
```

未配置时触发相关高级接口，系统会返回明确的提示信息，不会影响基础复盘、看盘与行情功能。

---

## 项目结构

```text
PanPulse/
├── backend/                     FastAPI 后端
│   ├── main.py                  入口（uvicorn main:app）
│   ├── config.py                环境变量配置（读取 backend/.env）
│   ├── free_market_sources.py   免费公开行情源适配（搜索 / 行情 / K线 / 指数 / 当日截面）
│   ├── tushare_client.py        行情数据聚合与可选 Tushare 懒加载代理
│   ├── local_security.py        本机写鉴权与局域网远程只读门禁
│   ├── db.py                    SQLite 连接与表结构初始化
│   ├── stocks_api.py            行情与复盘市场接口
│   ├── reviews_api.py           复盘记录与风控设置 CRUD
│   ├── watchlist_api.py         盘中盯单与自选监控接口
│   ├── news_api.py              财经快讯聚合接口
│   ├── requirements.txt
│   └── .env.example
├── frontend/                    Next.js 16 + TypeScript + Tailwind + ECharts 前端
│   ├── app/                     页面路由（/、/intraday、/watch）
│   ├── components/              大盘判词 / K线分时 / 交易纪律 / 盯单 / 快讯组件
│   ├── lib/api.ts               同源 API 请求封装
│   ├── lib/demoSnapshot.ts      GitHub Pages 静态只读演示快照拦截器
│   └── public/demo-snapshot.json 脱敏静态演示快照
├── scripts/
│   └── capture_demo_snapshot.py 隔离临时库采集脱敏演示快照脚本
└── docs/assets/readme/          README Banner、高清界面截图与交互动图
```

---

## 快速启动

### 方式一：AI 助手一句话部署（推荐，不会敲命令也能装）

如果你电脑上装了能操作本机终端的 AI 助手（如 **WorkBuddy / Trae / Cursor / Claude Code** 等），直接复制下面这句话发给它即可自动克隆、配置环境并启动：

```text
帮我把 GitHub 上的 panghu1638/PanPulse 克隆并部署到这台电脑上：先按 README 配置 Python 虚拟环境和 backend/requirements.txt 启动 8000 端口后端（默认免费行情源，无需配置 TUSHARE_TOKEN），再在 frontend 目录安装依赖启动 3000 端口前端，全部就绪后告诉我打开 http://localhost:3000
```

> 如果使用 **豆包 / DeepSeek** 等聊天型 AI，也可以直接把仓库地址 `https://github.com/panghu1638/PanPulse` 发给它，让它一步步指导安装或帮你看报错截图排错。

### 方式二：手动命令行启动

#### 环境要求
- Python 3.10+（推荐 3.12）
- Node.js 18+（推荐 20/22）

### 1. 启动后端（端口 8000）

```bash
cd backend
cp .env.example .env   # 可选：不填 TUSHARE_TOKEN 也可直接走免费接口启动
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

启动后访问 `http://127.0.0.1:8000/api/health` 确认服务正常（返回中包含 `data_mode: "free"` 或 `"tushare"`），访问 `http://127.0.0.1:8000/docs` 可查看 FastAPI 自动生成的交互式接口列表。

### 2. 启动前端（端口 3000）

另开一个终端：

```bash
cd frontend
npm install
npm run dev
```

浏览器打开 `http://localhost:3000` 即可使用。

### 3. 本地构建静态只读演示版（可选）

如需刷新脱敏演示快照或本地构建 GitHub Pages 静态导出包：

```bash
# 使用完全隔离的临时 SQLite 库 + 免费行情源重新采集脱敏快照（不触碰 backend/reviews.db）
python scripts/capture_demo_snapshot.py

# 构建静态只读演示产物到 frontend/out/
cd frontend
npm run build:demo
```

> **安全边界说明**：
> - `npm run dev` 和 `npm run start` 默认仅绑定本机回环地址 `127.0.0.1:3000` 并开启 `GPGZT_LOCAL_EDGE=1`，本机浏览器可正常读写复盘记录。
> - 如需在局域网或手机/平板上**只读浏览**，可另起一个只读实例：`npm run start:remote`（默认监听 `0.0.0.0:3100`，自动剥离写入凭据，所有写入操作返回 `403` 保护本地数据）。
> - `start:remote` 仅适用于可信内网 / Tailscale 个人只读场景，**请勿直接将本地实盘数据库实例暴露到公网**；对外展示请使用静态演示导出模式（`npm run build:demo`）。
> - 如需修改后端端口，可在 `frontend/.env.local` 中设置 `BACKEND_ORIGIN=http://127.0.0.1:新端口`（推荐，继续走 Next 同源 `/api/*` 代理；也可设 `NEXT_PUBLIC_API_BASE`）。

---

## 常见问题

**Q：启动或查询时提示「未检测到 TUSHARE_TOKEN」**  
说明当前触发了免费接口无法覆盖的高级/历史批量接口（如历史全市场资金流、ETF 份额或历史某日全市场截面）。如需使用该模块，请自行注册 Tushare（按需充值积分）后将 Token 填入 `backend/.env` 的 `TUSHARE_TOKEN`。

**Q：免费行情偶尔出现超时或连接重置**  
公开行情端点存在不定期限频或网络波动，系统已内置缓存与东财/腾讯/同花顺多源回退，稍等片刻重试即可；如在公司代理环境下直连异常，可检查系统代理配置。

**Q：本地数据存在哪里？**  
复盘记录默认保存在 `backend/reviews.db`（SQLite，已被 `.gitignore` 忽略，不会随代码提交）。
