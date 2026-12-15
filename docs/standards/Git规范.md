# Git 规范

> 依据仓库实际做法整理：主线 `master`，功能改动在独立分支，版本发布打 `v<VERSION>` 标签，提交信息使用 `type(scope): 摘要`。
> 仓库当前**没有** PR 模板、分支保护、自动发布流水线；本文只写已有或已约定执行的做法，新增流程需先落地再补进来。

## 1. 分支

| 用途 | 做法 |
|---|---|
| 主线 | `master`（`origin/master` 为准） |
| 功能/修复 | 从 `master` 切独立分支，例如 `trae/<任务标识>`、`feat/<主题>`、`fix/<主题>` |
| 发布 | 不单独开 release 分支；确认封包后由 `master` 打标签 `v<VERSION>` |
| 紧急修复 | 同样走独立分支，验证通过后合回 `master` |

约定：

- 不在 `master` 上直接堆未验证的改动；不在别人的分支上强行提交。
- 不制造 detached HEAD。查看历史用 `git show` / `git diff` / `git log`，不要用 `git checkout <commit>` 切工作区。
- 合并前先同步 `origin/master`，冲突就地解决；**不对 `master` 强推**，不重写他人提交。

## 2. 提交信息

格式：

```
<type>(<scope>): <一句话摘要>

<可选正文：为什么改、影响范围、验证方式>
```

- `type` 取 `feat` / `fix` / `refactor` / `docs` / `test` / `chore` / `perf`。
- `scope` 用模块名：`desktop`、`backend`、`frontend`、`docs`、`release` 等。
- 摘要用中文，动词开头，不超过一行；仓库现有示例：
  `feat(desktop): 迁移 Electron 外壳并发布 2.6.0.0`
- 涉及冻结区展示层改动时，正文必须写明「仅展示层，未改计算」，并附自检命令结果。
- 一个提交只做一件事；文档与代码尽量分开提交，便于回滚。

## 3. 提交前自审

必须依次执行并人工看结果：

```powershell
git status
git diff
git diff --stat
```

检查项：

- [ ] 没有 `git add -A` / `git add .` 盲提交；只暂存本次相关文件。
- [ ] 没有把 `.env`、`api keys/`、`*凭证*.txt`、`backend/data/`、`logs/`、`代码备份/`、`installer/archive/`、构建产物加进索引。
- [ ] 冻结区 diff 为空，或只有已声明的展示分支/文案改动。
- [ ] 没有覆盖他人未提交的改动；冲突处已确认归属。
- [ ] 测试与覆盖率门槛已跑过（见 `docs/standards/测试规范.md`）。
- [ ] 本次不涉及打包时，`VERSION` 与 `desktop/package.json` 未被顺手修改。

## 4. 版本与 CHANGELOG 同步

版本唯一真源是根 `VERSION`。发版时必须同时一致：

| 位置 | 值（2.6.0.0 示例） |
|---|---|
| 根 `VERSION` | `2.6.0.0` |
| `desktop/package.json` → `version` | `2.6.0`（semver） |
| `desktop/package.json` → `build.buildVersion` | `2.6.0.0` |
| `desktop/package.json` → `build.nsis.uninstallDisplayName` | `OKEworkplace 2.6.0.0` |
| `CHANGELOG.md` | 新增 `## [2.6.0.0] - YYYY-MM-DD` 段落 |
| Git 标签 | `v2.6.0.0` |

- `CHANGELOG.md` 必须写清「影响界面」与「需要重新打包」两行（现有格式）。
- 只改文档/测试、不重打包的改动，不改 `VERSION`、不打标签。
- 版本号只在封包获批后统一修改，避免开发过程中反复漂移。

## 5. 合并与标记

1. 功能分支自测通过后，合回 `master`（本地或远端合并均可，仓库未强制 PR）。
2. 合并后在 `master` 上再跑一次 `pytest backend/tests`，确认无回归。
3. 封包获批、安装包验收通过后，在对应提交上打附注标签：

```powershell
git tag -a v2.6.0.0 -m "OKEworkplace 2.6.0.0"
git push origin master --tags
```

4. 标签与提交一经推送不改写；发现问题用新版本号（例如 `2.6.1.0`）修复，不移动旧标签。
5. 推送、合并、打标签都需要用户明确指示；未获授权不 `git push`。

## 6. 禁止事项

- 禁止 `git add -A`、`git commit -a` 盲提交。
- 禁止提交真实密钥、凭证、运行数据库、日志与备份目录。
- 禁止 `git push --force` 到 `master` 或他人分支。
- 禁止在未确认时改 `VERSION`、打包、覆盖 `desktop/release` 产物。
- 禁止为了「干净」删除他人未提交改动或整目录还原。
