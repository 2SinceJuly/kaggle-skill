# Kaggle Skill

我把平时用来打 Kaggle 的两个 Skill 合到了一起。一个负责翻比赛规则、高分 Notebook 和讨论区，另一个负责做实验、记结果，最后帮我挑交哪一版。

有时间、有算力，就拿比赛数据自己训。快截止了，就从能跑通的公开方案起步。两条路线都要留出验证、排队和排错的时间。最后选提交时，再把公榜分数、独立验证和留出集结果放到一起看。

## 安装

在 macOS 或 Linux 上使用 Python 3.11 及以上版本。以 Codex 为例，把仓库里的整个 [kaggle](kaggle/) 目录放进本机的 skills 目录。下面的命令遇到已有安装会保留原目录。

```sh
git clone https://github.com/2SinceJuly/kaggle-skill.git
cd kaggle-skill
skills="${CODEX_HOME:-$HOME/.codex}/skills"
mkdir -p "$skills"
if [ -e "$skills/kaggle" ] || [ -L "$skills/kaggle" ]; then
  echo "已有 kaggle，请先检查已有版本，未覆盖。"
else
  cp -R kaggle "$skills/kaggle"
fi
```

在新会话中用 `$kaggle` 调用。其他支持本地 Skill 的助手也可以加载 [SKILL.md](kaggle/SKILL.md) 和同目录下的资源。

## 怎么用

**刚拿到比赛链接**

> $kaggle 帮我读一下这场比赛的规则、公开方案和讨论。我能用 12 个 GPU 小时，周末有空。算上排队、推理和评分，还有几轮实验的时间？先做调研，不报名、不提交。

**已经有一个能跑的版本**

> $kaggle 看看当前目录里的实验记录。固定验证集和算力预算，把上次改动里有效的部分拆开测。把没有提升的也记下来。

**准备交卷**

> $kaggle 按本场允许的最终提交数量复核候选。看看公榜和本地结果哪里打架，哪些版本总错在同一批样本上。列出推荐的提交编号和理由，先别替我勾选。

## 不登录也可以试

从仓库根目录运行。下面只会搜索本地笔记，并在新建的临时目录里初始化实验记录。

```sh
python3 kaggle/scripts/solution_library.py search retrieval reranking --limit 3
work="$(mktemp -d)"
python3 kaggle/scripts/workspace.py init "$work"
python3 kaggle/scripts/workspace.py status "$work"
```

[公开方案库](kaggle/references/solution-library.md) 包含 49 场比赛的 81 条中文笔记，其中有 67 条方案和 14 条讨论。这些笔记的原始查证日期是 2026 年 11 月 19 日，每条都保留了原始链接和适用条件。历史材料用于找思路，当届比赛要重新核对规则、权重与数据许可。

| 想做的事 | 从这里开始 |
| --- | --- |
| 估算训练成本、决定复现还是自训 | [参赛决策](kaggle/references/decisions.md) · [实验设计](kaggle/references/experiments.md) |
| 防止数据泄漏、保留独立验证数据 | [可信评估](kaggle/references/evaluation.md) · [数据划分](kaggle/references/data-and-inference.md) |
| 对比预测、记录版本和结果 | [分析工具](kaggle/references/analytics.md) · [实验台账](kaggle/references/state.md) |
| 检查提交格式、选版本、赛后复盘 | [平台工具](kaggle/references/platform-tools.md) · [最终选择](kaggle/references/finish.md) |

## 可选功能与权限

本地分析和测试只用 Python 标准库。搜索扩展索引需要 PyYAML。同步原文按来源需要 Kaggle SDK、requests 或 Git。连接平台需要配置相应的账号和工具，训练框架按比赛准备。

持续托管需要单独配置[授权范围](kaggle/references/mandate.md)、[执行器](kaggle/references/managed.md)和[平台桥接](kaggle/references/competition-adapter.md)。默认桥接使用本机 Codex CLI，也能指定其他命令。安装本身不会报名、训练、提交或启动后台任务。

托管会以当前用户权限执行生成的训练和验证代码。请在隔离环境中运行，配置实际的费用上限，单独控制封存集的访问权限。比赛工作区应放在仓库外，凭据、原始数据、模型、日志和平台回执请保留在私有环境。

## 离线测试

```sh
python3 -m unittest discover -s kaggle/tests -v
```

测试使用合成数据和模拟平台，涵盖划分、指标、预算、恢复、留出集和最终提交回读。真实比赛的账号权限、运行资源和评分需要另行验证。独立验证可以降低过拟合风险，不能保证拿牌。

## 来源与许可

本项目基于 [Kaggle Racecraft Skill](https://github.com/yueyifei0716/kaggle-racecraft-skill) 整理，合并了我本地的公开方案研究笔记，调整了路线选择、模型配置和使用说明。代码沿用 [MIT 许可](LICENSE)。

扩展索引取自 [Farid Rashidi 的 Kaggle Solutions](https://github.com/faridrashidi/kaggle-solutions)，附有[固定版本和校验值](kaggle/library/discovery/source.json)及[原始许可](kaggle/library/discovery/LICENSE.md)。引用的文章、Notebook、比赛数据和模型各自保留原有使用条件。
