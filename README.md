# SOFC / SOEC 竞品情报归档

用于持续沉淀 SOFC / SOEC 竞品、产业链与行业动态。当前流程将**情报发现与 AI 分析**和**网页高保真归档**分开：ChatGPT 负责监测、筛选和生成结构化 handoff，GitHub Actions 负责抓取原网页、保存证据、生成阅读页、打包 ZIP，并按需通过 Gmail 发送。

## 技术路线

```text
ChatGPT 定时情报监测
        ↓
筛选 / 去重 / AI 结构化分析
        ↓
handoff/YYYY-MM-DD.json
        ↓
GitHub Actions
        ↓
scripts/package_handoff_sourcefirst.py
        ↓
原网页 + 图片 + MHTML + 截图归档
        ↓
分层 HTML 情报库
        ↓
ZIP + Actions Artifact + 可选 Gmail
```

仓库侧**不调用 OpenAI API，也不需要配置 OpenAI API Key**。AI 分析在 handoff 生成阶段完成，归档脚本只负责确定性抓取、整理和渲染。

## 情报分类

当前归档统一使用 5 个一级分类：

1. `01_国内竞品与产业链`
2. `02_海外SOFC系统厂商`
3. `03_SOEC与电解制氢`
4. `04_供应链材料与核心部件`
5. `05_论文专利政策趋势`

旧 handoff 中的历史分类会在打包时兼容映射到新目录。

## handoff 数据

每日筛选后的情报写入：

```text
handoff/YYYY-MM-DD.json
```

每条情报包含公司、标题、发布日期、来源、原始 URL、相关性说明等字段。高价值条目还包含结构化 `ai_analysis`：

```json
{
  "one_line": "一句话结论",
  "key_facts": [
    {"label": "项目规模", "value": "2.4 GW"}
  ],
  "what_happened": "发生了什么",
  "why_it_matters": "为什么值得关注",
  "industry_significance": "对行业可能意味着什么",
  "competitive_context": "竞品及历史背景",
  "follow_up": [
    "后续需要持续核对的事项"
  ]
}
```

其中事实字段应来自已核对的公开来源；分析部分允许进行行业解释，但应明确区分事实、判断和证据不足的部分。handoff 只保存结构化信息和必要摘要，不复制完整受版权保护的网页正文。

## 高保真网页归档

GitHub Actions 使用 Playwright Chromium 打开原始来源页面并归档。当前逻辑会：

1. 等待 JavaScript 页面渲染并自动滚动，触发懒加载。
2. 从常见新闻/CMS 正文容器中选择最完整的可见正文。
3. 兼容 `data-src`、`data-original`、`data-lazy-src` 等懒加载图片。
4. 保存浏览器渲染后的 HTML。
5. 使用 Chrome DevTools Protocol 保存 MHTML。
6. 保存整页截图。
7. 下载正文相关图片。
8. 根据抓取结果生成 `article.md`。
9. 将 AI 分析、原始正文和图片整合到文章 `index.html`。
10. 生成独立的 `source_info.html` 作为来源与证据核验页。

抓取失败不会伪造正文；应以保存的来源信息、抓取状态和原始证据为准。

## 归档目录

最终 ZIP 采用“分类 → 企业 → 文章”的分层结构：

```text
SOFC竞品情报_YYYY-MM-DD/
├── INDEX.html
├── manifest.json
├── 01_国内竞品与产业链/
│   └── 企业名称/
│       ├── index.html
│       └── 文章/
│           └── 文章标题/
│               ├── index.html
│               ├── article.md
│               ├── analysis.html
│               ├── source_info.html
│               ├── metadata.json
│               ├── browser_capture.json
│               └── original/
│                   ├── page.html
│                   ├── page.mhtml
│                   ├── screenshot.png
│                   └── images/
├── 02_海外SOFC系统厂商/
├── 03_SOEC与电解制氢/
├── 04_供应链材料与核心部件/
└── 05_论文专利政策趋势/
```

### 页面用途

- **根目录 `INDEX.html`**：整期情报总入口，按分类、企业和文章组织。
- **企业 `index.html`**：查看该企业本期归档文章。
- **文章 `index.html`**：主要阅读页，包含 AI 分析、核心事实、原始正文和图片。
- **`source_info.html`**：证据核验页，查看来源、关键原文摘录和原始归档入口。
- **`original/`**：原始证据层，保存 HTML、MHTML、整页截图及下载图片。
- **`metadata.json` / `browser_capture.json`**：供程序核验抓取状态和结构化元数据。

日常阅读优先打开文章 `index.html`；需要核实事实时再进入 `source_info.html` 或 `original/`。

## GitHub Actions

工作流位于：

```text
.github/workflows/handoff-report.yml
```

当 `main` 分支的 `handoff/*.json` 更新时，会自动执行归档流程。也可以在 Actions 页面手动运行，并指定 handoff 文件以及是否发送邮件。

仅修改 README、脚本或其他非 handoff 文件，不会因为 `handoff/*.json` 的 push 触发条件而自动发送日报邮件。

## 邮件与 Secrets

需要发送邮件时，在：

`Repository → Settings → Secrets and variables → Actions`

配置：

| Secret | 用途 |
| --- | --- |
| `GMAIL_USER` | Gmail 发件邮箱 |
| `GMAIL_APP_PASSWORD` | Gmail App Password |
| `REPORT_TO` | 收件人邮箱，多个地址可用英文逗号分隔 |

是否发送邮件由工作流运行参数控制。完整归档同时保留在 GitHub Actions Artifact 中，便于下载和检查。

## 手动测试

需要验证归档逻辑而不发送邮件时：

1. 进入仓库 **Actions**。
2. 打开 handoff 报告工作流并选择 **Run workflow**。
3. 指定需要测试的 `handoff/YYYY-MM-DD.json`。
4. 将 `send_email` 设为 `false`。
5. 运行完成后下载 Artifact。
6. 优先检查文章 `index.html`，再核对 `article.md`、`source_info.html`、`original/page.mhtml`、截图和图片目录。

## 设计原则

- **来源优先**：重要事实必须能够回到原始来源核验。
- **AI 与证据分离**：AI 负责解释和组织，不替代原始证据。
- **可离线阅读**：核心正文、图片和分析进入 ZIP，可作为长期竞品知识库保存。
- **允许空日报**：没有高价值新增时不为了数量强行收录低价值新闻。
- **持续可追踪**：除当天事件外，重点记录值得继续验证的项目节点、订单、产能、成本、效率和供应链变化。
