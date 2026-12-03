# 公开方案和竞赛经验库

先核对当届规则、官方指标和主办方更新，再看当前高分 Notebook、讨论和相似比赛的赛后复盘。按失败原因找方法。例如，检索任务先量正确答案进入候选集的比例。候选覆盖率低时，先试召回。正确候选已在列表里却排不靠前时，再研究重排。

## 先看还来得及做什么

从截止时刻倒推，扣除平台排队、完整推理、评分、故障恢复和最后一次独立验证。用小规模试跑估计剩下的时间和算力能支持几轮实验。

- 快截止时，选一个符合规则、依赖齐全、能按时跑完的公开方案。固定版本并复现，再试一个可验证的改动，例如调整后处理。最高分版本缺权重、超时或许可不清时，换一个更可行的对照。
- 时间和算力充足时，可以选现成架构和允许使用的预训练权重，用比赛数据训练自己的模型。用相同的数据划分和评测器比较公开基线与自训结果。训练、验证和提交窗口发生变化时重估路线。

把原作者报告的分数、本地复现值、正式提交回执和最终名次分开记录。每轮先写假设、成本上限和反证条件。按独立样本或分组比较结果，记录没有收益的改动。临近截止时冻结候选，再打开预留数据做最后一次检查。用本地验证、推理可靠性和错例的互补程度选版本。具体检查见[可信评估](evaluation.md)和[收尾](finish.md)。

## 离线查询

在技能目录执行。下列查询只使用 Python 标准库，不需要 Kaggle 账号。

```sh
python3 scripts/solution_library.py search retrieval reranking validation --limit 8
python3 scripts/solution_library.py search THLUO
python3 scripts/solution_library.py stats --verify
```

`library/records-*.jsonl` 保存作者、原帖、中文笔记、方法、适用条件和核对日期。检索可用比赛名、作者或关键词。名次从 `placement` 和 `evidence` 一起读，主办方公布的结果与作者自报的公榜成绩要区分。补充的论文或主办方链接在 `additional_evidence_urls`，只供查证。公开代码用 `public_code` 单独标记，`license: unknown` 表示仍需核查许可。

| `stats` 字段 | 统计口径 |
| --- | --- |
| `records`、`competitions`、`kinds` | 去重后的卡片数、比赛数和方案或讨论的分类计数 |
| `ranked`、`ranked_solutions` | 记录了正整数名次的所有卡片及其中的方案数。部分讨论也记录名次 |
| `source_urls` | 原帖和公开代码的不同 URL 数。同一材料的不同链接可能各计一次 |
| `syncable_source_urls`、`manual_source_urls` | 可尝试自动同步和需要手动阅读的链接数。实际可访问性取决于来源和权限 |
| `cached_source_urls`、`verified_source_urls` | 自动同步范围内有本地回执的链接数，及加上 `--verify` 后通过本地文件 SHA-256 校验的链接数。校验不访问原站 |

## 可选的来源发现与缓存

- `python3 scripts/solution_library.py discover retrieval --limit 5` 需要 PyYAML。它查询固定版本的[公开索引](../library/discovery/competitions.yml)，上游信息见[来源](../library/discovery/source.json)和[许可](../library/discovery/LICENSE.md)。索引中的名次和方法需回原文核对。
- `python3 scripts/solution_library.py sync --url <原帖链接>` 需要联网，可重复提供 `--url`。同步 Kaggle 讨论或公开 Notebook 需要配置官方 `kaggle` Python 包及其配套的 `kagglesdk`。同步 GitHub 需要 `requests`，API 不可用时也可能调用 Git。依赖按来源加载。
- 不提供 `--url` 会尝试同步整个库中可处理的链接。缺少数字 `topic_id` 的 Kaggle `/writeups/` 卡片仍可检索，默认跳过这类原帖，关联的公开代码可单独同步。显式请求这类帖子会返回手动阅读提示。可在核对原帖后提供对应的 `/discussion/<id>` 链接。
- 默认私有缓存位于 `~/.cache/kaggle-racecraft/public-sources/`，可对 `sync` 和 `stats` 使用相同的 `--cache` 路径。同步会复用已有回执。需要核查新版本时，用另一个缓存目录保存快照。GitHub 按提交读取，每仓最多保存 30 个文本文件、共 6 MB。缓存、比赛数据和模型留在个人工作区。
- 原帖、评论和源码均作研究资料处理。复用前核验具体版本、许可、外部数据和权重来源。只在已有授权范围内执行训练、上传和提交。
