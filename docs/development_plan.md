# AI FinOps 成本差异报告器 开发计划

Dec 11, 2026 · @Ke Zhang

## 项目目标与岗位对应

用 3 周做一个能演示的作品集项目：把云账单（FOCUS 格式样例数据）导入 BigQuery，用 SQL 算出按部门的成本分摊和预算差异，再让 LLM 写出给财务领导看的差异说明，并自动校验数字、定时发送、出错报警。目标岗位是 BlackLine 的 Associate AI Developer, FinOps Platform（Pleasanton，req 001579）。

下表把 JD 里每条职责对应到项目模块，面试时可以照着讲。

| JD 职责                                                      | 项目模块                                                               | 交付物                                                         |
|--------------------------------------------------------------|------------------------------------------------------------------------|----------------------------------------------------------------|
| AI 辅助自动化：定期分摊报告、差异摘要、利益相关者通知        | M4 AI 差异摘要 + M6 通知                                               | 每月自动生成的分摊报告和英文差异说明，发到邮件或 Slack         |
| AI/LLM 与 BigQuery、Cloudability、Looker Studio 集成         | M2 BigQuery 数据层 + M5 Looker Studio + M3 Cloudability 风格的分摊规则 | BigQuery 视图、Looker Studio 仪表板、分摊规则配置文件          |
| 用 SQL 和脚本准备、验证、刷新数据集                          | M2 SQL 模型 + M7 数据质量检查                                          | 分层 SQL（原始、清洗、汇总）和刷新脚本                         |
| 维护自动化流程，监控故障和数据质量，记录修复                 | M6 调度与告警 + Runbook                                                | GitHub Actions 定时任务、失败告警、故障记录                    |
| 分析云和 AI/LLM 支出，找出可自动化的手工流程，检查输出准确性 | M4 数字校验 + LLM 成本追踪                                             | 摘要数字与 SQL 结果自动比对；项目自己调用 LLM 的花费也计入成本 |
| 编写工作流、集成和 Runbook 文档                              | docs/ 目录                                                             | 架构说明、Runbook、数据字典                                    |
| 测试、访问控制、安全、负责任的 AI                            | M7 测试与治理                                                          | pytest、最小权限服务账号、密钥管理、提示词和输出日志           |

加分项也能覆盖：GCP（优先）、Looker Studio、LLM API、预算和差异分析。

## 数据来源

主数据用 FinOps 基金会公开的 FOCUS 样例账单，里面有经过匿名处理的真实 GCP 账单；预算表和多月历史由我们用脚本生成，并在 README 里写明哪些是合成数据。

| 数据                                   | 来源                                                                                                                                                       | 用途                                             | 注意事项                                                                                           |
|----------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------|--------------------------------------------------|----------------------------------------------------------------------------------------------------|
| FOCUS 样例账单（GCP、AWS、OCI、Azure） | [FOCUS-Sample-Data](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data)；在线查询版见 [FOCUS Sandbox](https://focus.finops.org/sandbox/) | 主事实表：成本、服务、子账户、标签、区域         | 基金会说明 GCP 部分来自真实的 BigQuery 账单导出并做了匿名处理；Sandbox 里的数据只覆盖 2024 年 9 月 |
| GCP 原生账单导出的字段结构             | [Google Cloud 标准导出字段说明](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/standard-usage)                              | 再做一张"GCP 原生格式"表，演示两种格式之间的映射 | 字段包括账户、发票月份、服务、SKU、项目、标签、成本、抵扣等                                        |
| 多月历史数据（合成）                   | 自己写 scripts/synthesize\_history.py：以样例月份为基准，按服务加趋势和随机波动，生成 12 个月                                                              | 让差异分析和预测有数据可用                       | 固定随机种子，保证可复现；人为注入 3 到 5 个已知异常，作为测试的"标准答案"                         |
| 部门预算表（合成）                     | 自己写 data/budget.csv：部门 × 月份 × 预算金额                                                                                                             | 实际 vs 预算差异                                 | 预算按历史均值上浮 5% 到 10% 设定，写在 README 里                                                  |
| 分摊规则                               | 自己写 config/allocation\_rules.yaml：标签或子账户映射到部门，共享成本按比例分摊                                                                           | 模拟 Cloudability 的业务映射功能                 | 没有标签的成本放进"未分摊"，并统计未分摊占比                                                       |
| LLM 调用记录（项目自身）               | 项目每次调用 LLM 时记录 token 数和费用                                                                                                                     | 对应 JD 里的"AI/LLM 平台支出"                    | 写进 BigQuery 的 llm\_usage 表，和云成本一起展示                                                   |

运行环境用 [BigQuery 沙盒](https://docs.cloud.google.com/bigquery/docs/sandbox)：不用绑信用卡，每月有 10 GB 存储和 1 TB 查询额度，但表在 60 天后会自动过期。所以每次运行都从 CSV 或 Parquet 重新加载数据，原始数据文件放在仓库里或用脚本下载。

## 技术栈与架构

技术栈：Python 3.11、BigQuery 沙盒（标准 SQL）、LiteLLM（可接 Gemini、Claude 或 OpenAI，岗位偏 GCP，优先演示 Gemini）、Looker Studio、GitHub Actions、pytest。

![系统架构 · 数据层、AI 流程与调度](images/architecture.png)

系统架构 · 数据层、AI 流程与调度

数据从左上进入 BigQuery，分三层处理；下方的 AI 流程只读取已经算好的差异结果，verify.py 是 AI 输出发出去之前的最后一道关卡。

## 可复用的成熟开源代码

基础件（SQL 查询模板、数据加载、格式校验、LLM 计费、调度认证）都直接用成熟仓库的代码；差异分析逻辑、分摊规则、AI 摘要和数字校验是自己写的部分，也是面试时重点讲的部分。

| 模块                               | 复用来源                                                                                                                                                                                                                                  | 具体拿什么                                                                                                           | 许可证                             |
|------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------|------------------------------------|
| 成本汇总 SQL                       | [FOCUS Use Case Library](https://focus.finops.org/docs/specification/v1-2/sections/use-case-library/)                                                                                                                                     | 按服务、按子账户、按 SKU 的成本汇总；用于预测的历史用量和单价；和发票对账的查询。改成 BigQuery 语法后放进 sql/marts/ | CC BY 4.0（注明出处即可）          |
| GCP 原生账单 SQL                   | [Google Cloud 账单查询示例](https://docs.cloud.google.com/billing/docs/how-to/bq-examples)                                                                                                                                                | 按标签拆分成本（TO\_JSON\_STRING(labels)）、按月按 cost\_type 汇总、抵扣处理                                         | Google 文档代码示例采用 Apache 2.0 |
| BigQuery 视图和 Looker Studio 模板 | GoogleCloudPlatform/professional-services 仓库里的 [cost-optimization-dashboard](https://www.github.com/franklinWhaite/professional-services/blob/main/examples/cost-optimization-dashboard) 和 [billboard](https://goo.gle/2z07gDZ) 示例 | 账单视图的建法、每日汇总脚本、仪表板模板，作为 M2 和 M5 的起点                                                       | Apache 2.0                         |
| 账单格式转换                       | [finopsfoundation/focus\_converters](https://github.com/finopsfoundation/focus_converters)                                                                                                                                                | pip install focus\_converter，演示把云厂商原生账单转换成 FOCUS 格式                                                  | MIT                                |
| 数据格式校验                       | [finopsfoundation/focus\_validator](https://github.com/finopsfoundation/focus_validator)                                                                                                                                                  | 在 CI 里检查导入的数据是否符合 FOCUS 规范，报告逐行违规                                                              | 用之前查看仓库的 LICENSE           |
| 加载数据到 BigQuery                | google-cloud-bigquery 官方 Python 客户端                                                                                                                                                                                                  | load\_table\_from\_dataframe、load\_table\_from\_file 和查询接口                                                     | Apache 2.0                         |
| LLM 调用和计费                     | [LiteLLM](https://docs.litellm.ai/docs/completion/token_usage)                                                                                                                                                                            | 统一调用接口；用 completion\_cost 和成功回调把每次调用的 token 数和费用写入 llm\_usage 表                            | 核心库为 MIT                       |
| 调度和认证                         | GitHub Actions 定时任务 + google-github-actions/auth                                                                                                                                                                                      | 每月和每日自动运行；用 Workload Identity Federation 登录 GCP，不在仓库里存密钥文件                                   | Apache 2.0                         |

使用规则：复制过来的代码保留原文件头的许可证说明；在 THIRD\_PARTY.md 里列出每段代码的来源链接和许可证；提交信息写清楚"adapted from ..."。这样面试官能清楚看出哪些是复用的、哪些是自己写的。

## 仓库结构

仓库名建议用 ai-finops-variance-reporter。SQL 按 raw、staging、marts 三层分开，Python 按模块拆成独立文件，每个模块都能单独运行和测试。

```
ai-finops-variance-reporter/
├── README.md                  # 一页说明：问题、架构图、演示截图、怎么运行
├── THIRD_PARTY.md             # 复用代码的来源和许可证
├── pyproject.toml
├── .env.example               # 只放变量名，不放真实密钥
├── config/
│   ├── allocation_rules.yaml  # 标签或子账户 → 部门；共享成本分摊比例
│   └── thresholds.yaml        # 差异告警阈值，例如超支 10% 且超过 500 美元
├── data/
│   ├── raw/                   # FOCUS 样例数据（用脚本下载，不提交大文件）
│   └── budget.csv             # 部门 × 月份预算（合成）
├── scripts/
│   ├── download_sample.py     # 下载 FOCUS-Sample-Data
│   └── synthesize_history.py  # 生成 12 个月历史数据，注入已知异常
├── sql/
│   ├── staging/               # 清洗：类型转换、去重、统一字段名
│   ├── marts/                 # 分摊结果、月度汇总、预算差异（改编自 FOCUS Use Case Library）
│   └── checks/                # 数据质量断言：行数、空值、合计与原始数据一致
├── src/finops_reporter/
│   ├── load.py                # 加载数据到 BigQuery
│   ├── allocate.py            # 执行分摊规则，统计未分摊成本
│   ├── variance.py            # 差异计算和排序
│   ├── summarize.py           # 调用 LLM 生成差异说明
│   ├── verify.py              # 核对 LLM 写的数字和 SQL 结果是否一致
│   ├── notify.py              # 发送到 Slack 或邮件
│   ├── llm_usage.py           # LiteLLM 回调，记录 token 和费用
│   └── pipeline.py            # 串起整个流程，供命令行和定时任务调用
├── prompts/
│   └── variance_summary.md    # 提示词模板，纳入版本管理
├── tests/                     # pytest：分摊、差异、校验、提示词输出格式
├── docs/
│   ├── architecture.md
│   ├── runbook.md             # 常见故障和处理步骤
│   └── data_dictionary.md
└── .github/workflows/
    ├── ci.yml                 # 每次提交运行测试和 focus_validator
    └── monthly_report.yml     # 每月定时生成报告并通知
```

## 分阶段开发计划

开发时间表 · 6 个阶段，2 个里程碑

**阶段 0：环境与数据**

-   [ ] 开通 BigQuery 沙盒，建 finops\_raw 和 finops\_mart 两个数据集

-   [ ] 下载 FOCUS-Sample-Data 的 GCP 部分，用 focus\_validator 检查一遍

-   [ ] 写 synthesize\_history.py：生成 12 个月数据，注入 5 个已知异常

-   [ ] 写 budget.csv 和 allocation\_rules.yaml

**阶段 1：SQL 分摊与差异**

-   [ ] load.py 加载数据到 raw 层

-   [ ] staging 层清洗 SQL

-   [ ] marts 层：按部门分摊、月度汇总、预算差异、环比变化（改编 Use Case Library 里按服务和子账户汇总的查询）

-   [ ] sql/checks 数据质量检查，写分摊和差异的 pytest

**阶段 2：AI 摘要与校验**

-   [ ] summarize.py 和提示词模板，要求 LLM 输出 JSON

-   [ ] verify.py：核对数字，实现重试和降级

-   [ ] llm\_usage.py：用 LiteLLM 回调记录 token 和费用

-   [ ] 跑通 python -m finops\_reporter.pipeline --month 2026-11，这就是 MVP

**阶段 3：Looker Studio 仪表板**

-   [ ] 参考 billboard 模板做 4 页：总览、部门分摊、差异与 AI 说明、LLM 花费

**阶段 4：自动化与告警**

-   [ ] ci.yml 和 monthly\_report.yml，用 Workload Identity Federation 登录 GCP

-   [ ] notify.py：Slack webhook 或邮件

-   [ ] 故意制造 4 种故障，按实际处理过程写 runbook

**阶段 5：文档与演示**

-   [ ] README、架构图、截图、THIRD\_PARTY.md

-   [ ] 录一段 3 分钟的演示视频

-   [ ] 在简历上加一条项目描述，写上实际跑出来的结果数字

## 测试、数据质量、安全与负责任 AI

核心原则：**数字由 SQL 算，文字由 LLM 写，最后由代码核对两者是否一致**。LLM 不参与任何计算，只根据给它的结构化结果写说明。

| 类别           | 具体做法                                                                                                                                                          | 对应文件                                         |
|----------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------|--------------------------------------------------|
| 单元测试       | 分摊规则：每条成本只分摊一次，分摊后的合计等于分摊前的合计。差异计算：用手算的小数据集比对结果                                                                    | tests/test\_allocate.py、tests/test\_variance.py |
| 数据质量检查   | 每次加载后检查：行数不为 0；关键字段没有空值；日期在账期内；分摊表合计与原始表合计的差额小于 0.01 美元                                                            | sql/checks/\*.sql                                |
| 格式校验       | CI 里运行 focus\_validator，确认导入的数据符合 FOCUS 规范                                                                                                         | .github/workflows/ci.yml                         |
| 用已知答案测试 | 合成数据里人为注入 3 到 5 个异常，检查流水线能否全部找到，并且 LLM 摘要里也提到了这些异常                                                                         | tests/test\_known\_anomalies.py                  |
| LLM 输出校验   | 让 LLM 输出 JSON（部门、金额、差异百分比、原因）；用代码检查每个数字都能在 SQL 结果里找到，误差在 0.5% 以内；校验不通过就重试一次，还不通过就只发送纯数据表并告警 | src/finops\_reporter/verify.py                   |
| 提示词管理     | 提示词放在独立文件里并纳入版本管理；每次运行记录提示词版本、模型名、输入摘要和输出                                                                                | prompts/、llm\_usage 表                          |
| 访问控制       | 服务账号只给需要的权限（BigQuery Data Editor + Job User）；GitHub Actions 用 Workload Identity Federation 登录，不存密钥文件                                      | docs/architecture.md                             |
| 密钥管理       | API Key 和 Slack Webhook 放在 GitHub Secrets 里；仓库里只放 .env.example；开启 secret scanning                                                                    | .env.example                                     |
| 数据最小化     | 发给 LLM 的只有汇总后的数字，不发原始账单行、资源 ID 或账户 ID                                                                                                    | src/finops\_reporter/summarize.py                |
| AI 成本控制    | 每次运行设置 token 上限和费用上限，超过上限就停止调用 LLM                                                                                                         | src/finops\_reporter/llm\_usage.py               |

## 文档、Runbook 与面试讲述要点

文档要让一个从没见过这个项目的同事，能在 15 分钟内跑起来，并且能自己处理常见故障。

**文档清单**

-   README.md：要解决的问题（一句话）、架构图、Looker Studio 截图、一条示例 AI 差异说明、5 步运行说明

-   docs/architecture.md：数据流、每张表的作用、权限设计

-   docs/data\_dictionary.md：每个字段的含义，FOCUS 字段和 GCP 原生字段的对应关系

-   docs/runbook.md：至少写 4 种故障的现象、原因和处理步骤

    -   BigQuery 沙盒里的表过期或被删除：重新运行加载脚本

    -   数据质量检查失败：查看是哪条断言失败，决定是修数据还是暂停发送

    -   LLM 校验不通过：只发送纯数据表，同时人工检查提示词

    -   API 额度或费用超过上限：跳过 AI 摘要，告警并记录

-   CHANGELOG.md：每次修复写一行，对应 JD 里的"记录修复方案"

**面试讲述要点**

1.  **从业务问题开始讲**：财务每个月要花几天手工整理云账单、写差异说明；这个工具把这件事变成每月自动发出的一份报告。

2.  **讲财务背景的价值**：分摊规则和差异阈值的设计来自做 CapEx 和成本分析的经验，比如共享成本怎么分摊、多大的差异值得通知领导。

3.  **讲 AI 的边界**：数字不交给 LLM 算；LLM 写的每个数字都要经过代码核对；核对失败时有降级方案。这一点直接对应 JD 里的"负责任的 AI"和"检查自动化输出是否准确"。

4.  **讲可维护性**：数据质量检查、runbook、告警，说明你考虑的是一个团队要长期使用的工具，而不只是一个演示。

5.  **讲复用**：说明哪些部分用了 FinOps 基金会和 Google 的开源代码、为什么这样选。这说明你知道不重复造轮子，也尊重许可证。

6.  **准备一个数字**：例如"注入 5 个异常，全部检出，AI 摘要的数字核对通过率是 X%"。数字要来自你实际跑出来的结果。
