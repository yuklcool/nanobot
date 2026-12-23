# 上游同步与合并操作手册

收到“按照最新的合并流程执行”后，默认连续执行到合并后核验和汇报。流程仅更新 GitHub 仓库，部署和发布需另行指定。保留用户本地工作区，测试和构建只在 GitHub 上执行。

## 1. 执行范围与隔离原则

| 范围 | 执行动作 |
| --- | --- |
| 默认全流程 | 1) 快进同步 `HKUDS/nanobot` 默认分支→`main` 且最新正式 Release→`stable`；2) 将 `stable` 经 `codex/` 分支与 PR 合入 `develop` |
| 仅合并 `stable` 到 `develop` | **直接取远端现有 `origin/stable` 原样合入 `develop`**；绝不更新 `stable`/`main`，无需查询上游最新 Release |
| 仅同步（按指定分支） | 仅快进同步用户指定的 `main` 和/或 `stable`，不合入 `develop` |

- **工作区保护**：探测与 PR 管理优先用 `gh` 直接操作远端；合并与解冲突优先在远端隔离环境进行，Windows 本机临时克隆**仅限 `D:/temp/YYYY-MM_topic`**（只做源码查看、Git 操作与暂存后检查）。

## 2. 标准步骤与关键命令

1. **动态读取目标（只读）**
   - 读取远端 `yuklcool/nanobot` 当前 `main`/`stable`/`develop` SHA；仅当范围含同步上游时，查询上游默认分支与最新正式 Release（要求 `draft=false`、`prerelease=false` 且匹配 `vX.Y.Z`，校验规则复用 [scripts/upstream_stable.py](../scripts/upstream_stable.py)）：
   ```bash
   DEF_BR=$(gh api repos/HKUDS/nanobot --jq .default_branch)
   UP_MAIN=$(gh api "repos/HKUDS/nanobot/commits/${DEF_BR}" --jq .sha)
   TAG=$(gh api repos/HKUDS/nanobot/releases/latest --jq 'select(.draft==false and .prerelease==false)|.tag_name')
   UP_STABLE=$(gh api "repos/HKUDS/nanobot/commits/${TAG}" --jq .sha) # 解引用 tag 到 commit
   ```
2. **先全量校验快进，再写入目标分支（仅当范围含同步）**
   - 隔离仓库抓取 `origin` 与 `upstream` 后，**先同时检查**全部待同步分支（全流程同时检查 `main` 与 `stable`）：均须已相等（幂等跳过）或满足 `git merge-base --is-ancestor <当前> <目标>`；`stable` 还须满足基线为官方正式标签且不降级（见 [scripts/upstream_stable.py](../scripts/upstream_stable.py)）。任一失败立即停止、**一概不写**。
   - 两个分支都要更新时执行 `git push --atomic origin "$UP_MAIN:refs/heads/main" "$UP_STABLE:refs/heads/stable"`。只更新一个时仅传对应的 refspec。禁止强推或绕过分支保护。回读远端 SHA 核对目标，仅同步时直接汇报。
3. **创建集成分支、合并与草稿 PR**
   - 在隔离克隆内执行 `git fetch --no-tags origin`，记录 `BASE_DEVELOP=$(git rev-parse origin/develop)` 和 `TARGET_STABLE=$(git rev-parse origin/stable)`。全流程须确认后者与已核验的正式版一致。用版本标签或目标短 SHA 作为 `LABEL`，集成分支名记作 `BRANCH`。
   - 幂等判断：`git merge-base --is-ancestor "$TARGET_STABLE" refs/remotes/origin/develop` 为真则跳过建分支与 PR。
   - 基于最新远端 `origin/develop` 新建 `codex/upstream-<tag或shortsha>-integration`（使用 `git checkout -b`，**禁止 `checkout -B` 重置已有分支**；已有未合入同名分支时先核对再复用）。
   - 执行 `git merge --no-ff --no-commit "$TARGET_STABLE"`；Actions 可用时可参考 [upstream-stable.yml](../.github/workflows/upstream-stable.yml) 评估重叠与冲突。
   - **冲突原则**：保留上游会话、投递、命令分层与 Vite 懒加载构建边界，同时完整保留 OpenUI（`nanobot/openui/**`、`webui/src/openui/**`、`packages/client-events/openui.ts`、交互表单、历史/快照恢复、表格动作与只读查询）；锁文件与组件清单交由 GitHub 工具生成，不跑 `ruff format`。
   - 暂存后确认 `git ls-files -u` 为空，执行 `git diff --cached --check`。提交并推送集成分支，记录 `FINAL_SHA=$(git rev-parse HEAD)`。复用同目标 PR 或创建草稿，记下编号 `PR_NUM`，在正文记录目标、基线和冲突处理。
   ```bash
   gh pr create --repo yuklcool/nanobot --draft --base develop --head "$BRANCH" --title "Merge official Nanobot ${LABEL} into develop" --body "..."
   ```
4. **GitHub 云端验证（禁本地，绑定最终 SHA）**
   - 优先核对 [openui.yml](../.github/workflows/openui.yml) 与适用的 [upstream-stable.yml](../.github/workflows/upstream-stable.yml) 的运行记录。常规 [ci.yml](../.github/workflows/ci.yml) 默认面向 `main`，按需用 `gh workflow run ci.yml -R yuklcool/nanobot --ref "$BRANCH"` 补跑。核对实际 checkout 的 SHA，若为 PR 临时合并提交，须核对父提交与文件树。等待必需检查成功，未触发或跳过的专项须补验。
   - **Actions 禁用或拒绝调度时 → 本仓库 GitHub Codespace 独立目录**：用 `-R yuklcool/nanobot` 显式选定本仓库 Codespace（**不选列表第一**），在远端以 `mktemp -d` 建独立工作目录与新 `uv venv`（**不用 `rm -rf`、不用 `--system`**），检出确切 `FINAL_SHA` 后按 [openui.yml](../.github/workflows/openui.yml) / [ci.yml](../.github/workflows/ci.yml) 顺序执行依赖与清单校验、静态与类型检查、Python/前端/Playwright 专项、生产构建及 [packaged_gateway_smoke.py](../tests/openui/packaged_gateway_smoke.py) wheel 冒烟：
   ```bash
   gh codespace list -R yuklcool/nanobot --json name,repository,state
   # 选定本仓库 Codespace 后：WORK=$(mktemp -d) && VENV=$(mktemp -d) && uv venv "$VENV"
   ```
   - 检查失败时定位原因，在集成分支修复并推送。更新 `FINAL_SHA`，重跑受影响专项及浏览器、构建和 wheel 安装冒烟，覆盖 Gateway 认证、OpenUI 和快照恢复。在 PR 正文按提交记录实测结果及未覆盖范围。
5. **合并前核验、漂移处理、转 Ready 与 Merge Commit**
   - 核验 PR 的 `baseRefName == develop`、`headRefOid == FINAL_SHA`、必需检查已绑定 `FINAL_SHA` 且通过，并核对远端 `origin/develop` / `origin/stable` 是否漂移。
   - 若 `develop` 向前推进，在集成分支合入最新 `origin/develop`，更新 `BASE_DEVELOP` 和 `FINAL_SHA`，返回第 4 步重验。若历史被改写、目标 `stable` 改变或 PR 出现来源不明的提交，暂停合并并报告差异。
   - 草稿转为 ready 后再次核对基线、候选 SHA、必需检查及审批。满足仓库规则即执行合并，保留双亲历史。
   ```bash
   gh pr ready "$PR_NUM" --repo yuklcool/nanobot
   gh pr merge "$PR_NUM" --repo yuklcool/nanobot --merge --match-head-commit "$FINAL_SHA"
   ```
6. **合并后核验（从 PR 读 Merge SHA）**
   - 从 PR 读取合并提交 `MERGE_SHA`，再核验远端 `origin/develop` 包含 `MERGE_SHA`、`MERGE_SHA` 同时包含原 `develop` 与目标 `stable`，且 `tree` 与最终已验证 `FINAL_SHA` 一致（PowerShell 需给 `'SHA^{tree}'` 加单引号）：
   ```bash
   MERGE_SHA=$(gh pr view "$PR_NUM" --repo yuklcool/nanobot --json mergeCommit --jq .mergeCommit.oid)
   git fetch --no-tags origin '+refs/heads/develop:refs/remotes/origin/develop'
   test "$(git show -s --format=%P "$MERGE_SHA")" = "$BASE_DEVELOP $FINAL_SHA"
   git merge-base --is-ancestor "$MERGE_SHA" refs/remotes/origin/develop
   git merge-base --is-ancestor "$TARGET_STABLE" "$MERGE_SHA" && git merge-base --is-ancestor "$BASE_DEVELOP" "$MERGE_SHA"
   test "$(git rev-parse "${FINAL_SHA}^{tree}")" = "$(git rev-parse "${MERGE_SHA}^{tree}")"
   ```

## 3. 幂等、失败停止条件与汇报

- **幂等**：各分支已最新则跳过；`develop` 已包含目标 `stable` 则不建 PR；未合入同名 PR 先核对再复用。
- **立即停止**：最新 Release 非正式版；任一待同步分支不可快进或降级；无法明确契约的冲突；Actions 不可用且无本仓库可用 Codespace；验证失败或未绑定最终 SHA；不可恢复漂移；合并后祖先或 `tree` 核验失败。
- **汇报要点**：执行范围、各分支前后 SHA、PR 链接与冲突摘要、云端验证环境/最终 SHA/实跑项与未跑范围、从 PR 读取的 `MERGE_SHA` 及核验结果，以及「未部署、未发布、未改本地工作区」。

## 4. 历史实例（仅供参考，严禁硬编码为将来目标）

- **PR [#35](https://github.com/yuklcool/nanobot/pull/35)**（`codex/upstream-v050-integration` → `develop`）：集成 `v0.5.0`（`55265dc`），处理 22 个文本冲突并保留上游契约（含 `1ecf0d5` 将 OpenUI 表格检测保持在延迟加载 Markdown 边界之后）与 OpenUI 能力；最终 `1ecf0d5` 以 merge commit `13a87bf` 合入 `develop`。
- **验证记录**：仓库 Actions 拒绝调度，在 GitHub Codespaces 独立目录完成 Python 469、前端 214、末次修改后专项 69、Playwright 17、生产构建与 wheel 安装冒烟；未跑完整 Actions 矩阵。
