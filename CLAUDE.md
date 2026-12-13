@./AGENTS.md

项目说明、命令、架构和不变量见上面导入的 AGENTS.md（所有 AI 助手共用）。本文件只放 Claude Code 专用的补充规则；两者冲突时以本文件为准。

## 命令执行规则
- 每次只运行一条命令，不要用 `;`、`&&`、`||` 把多条命令串在一起
- 不要用括号子 shell `( ... )`
- 不要用 `python3 -c` 运行内联代码；需要跑 Python 时，先在项目里写成 .py 文件（例如 scripts/ 目录下）再运行
- 只读写项目文件夹里的文件，需要外部文件时先让我复制进来

## 工作方式
- 改动完成前先跑 `pytest -q`，如实报告结果（失败要贴输出）
- 改了 SQL、`config/allocation_rules.yaml` 或 `prompts/` 后，按 AGENTS.md 的“Invariants”一节检查版本号、测试和文档是否需要同步更新
- 每个修复在 `CHANGELOG.md` 记一行
- 只有我要求时才 commit / push；commit 前先从 `main` 切分支

## Local context
If a `.agent/` directory exists, read all files in it before starting work.
