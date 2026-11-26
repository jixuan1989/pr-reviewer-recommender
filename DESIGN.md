# PR Reviewer 自动推荐引擎 — 设计文档

> 目标：为 apache/iotdb 与 apache/tsfile 提供 GitHub Action，PR 打开时基于「涉及模块 + 模块关系 + 历史专长」自动推荐并请求 reviewer。
> 形态：GitHub Action（Python，零第三方依赖，API 走 runner 自带的 `gh` CLI）
> 版本：2026-11-26 修订（v1、v2、v2.1 完成于 2026-11-05；相对 v2.1 的改动见 §12）

## 1. 数据流

```
触发，二选一：
  A. pull_request_target: opened / ready_for_review（可选 synchronize）。workflow 文件必须在默认分支上。
  B. workflow_run（§12.2）：先由 pull_request 触发的 signal workflow 跑完——它没有权限、不检出、
     只 echo——再由它触发带写权限的 workflow。带写权限的那个必须在默认分支上，signal 要在每一个
     接收 PR 的分支上。ASF 的仓库只允许这一种。
  └─ composite action
      ├─ checkout（fetch-depth: 0，不保留凭据）：A 检出 PR 的 base 提交，B 检出默认分支
      │     不检出、也不运行 PR 里的代码
      ├─ REST：PR 作者、创建时间、是否 draft、目标分支、完整文件列表（超过 100 个文件时翻页）
      ├─ 模块解析：变更文件 → 模块集合 M（最长前缀匹配）
      ├─ 信号采集（参考时间 = PR 创建时刻；窗口 365 天）
      │   ├─ git log（本地，检出提交的历史，--no-merges）：commit 作者 × 模块，时间衰减
      │   ├─ REST commits?sha=<检出提交>：git 作者邮箱 → GitHub 账号
      │   ├─ GraphQL：最近 100 个已合并 PR 的 review 记录 × 模块，时间衰减
      │   └─ REST：当前打开的 PR 上各人被请求、尚未完成的 review 数（负载）
      ├─ 打分 + 过滤
      ├─ POST requested_reviewers：逐人请求，记下每个人的结果
      └─ 评论（新建，或就地更新上一次的）：推荐表 + 请求结果
```

为什么是 `pull_request_target`：从 fork 发来的 PR 在 `pull_request` 事件下拿到的是只读的
`GITHUB_TOKEN`，写评论会 403。两个仓库合并过的 PR 多数来自 fork（§6），这是常态而不是特例。
代价是它以默认分支的上下文、带写权限运行，所以 action 只读 base 提交，并把 PR 数据当数据看。

ASF 自己的 GitHub Actions 政策不允许在持有 token 的 workflow 里用这个事件，所以对这两个仓库，
能部署的其实是写法 B（§12.2）：信任边界相同，只是把「不可信的触发」和「带写权限的工作」拆进了两个 workflow。

## 2. 模块解析（modules.py）

规则按优先级，通用、不写死仓库：

1. **Maven 多模块**：递归扫描（深度 ≤ 2）所有 `pom.xml` 的 `<module>` 条目 → 模块 = 相对目录。
   如 iotdb 的 `iotdb-client`、`iotdb-core/datanode`，tsfile 的 `java/tsfile`、`java/common`。
2. **构建标记目录**：深度 1–2 的目录里有 `go.mod` / `CMakeLists.txt` / `pyproject.toml` / `setup.py` /
   `package.json` / `Cargo.toml` / `build.gradle` / `Makefile` 之一的，视为模块。
3. **兜底**：顶层目录即模块（tsfile 的 `docs`）。

跳过的目录按**完整目录名**比较（`.git`、`.github`、`target`、`node_modules`、`build`、`out`、`dist`）。
早先按前缀比较，会把 `distribution` 这种以 `dist` 开头的真实模块吞掉（2026-11-25 修正）。

文件 → 模块：最长前缀匹配。不属于任何模块的文件（如根目录 README）记为 `(root)`；
评分只看真正的模块，PR 只碰到 `(root)` 文件时才按 `(root)` 计，权重 0.2。

## 3. 信号与打分（history.py / reviewlog.py / score.py）

时间衰减：`w = 2^(−Δ天 / HL)`，半衰期 HL = 180 天。参考时间 = PR 创建时刻（回测时不产生未来信息泄漏）。
窗口（`--since` / `--before`）按提交的 **committer date** 截断，衰减按 **author date** 计算。

对候选 u、PR 涉及模块集合 M：

```
score(u) = [ Σ_{m∈M} rw(m)·( λc·C(u,m) + λr·R(u,m) ) + coupling(u, M) + seams(u, M) ] · workload(u)

C(u,m)   = Σ_{u 在模块 m 的 commit} w(t)              λc = 1.0
R(u,m)   = Σ_{u 对涉及 m 的已合并 PR 的 review} w(t)   λr = 2.5（review 是离任务更近的信号）
rw(m)    = 1；(root) 为 0.2
coupling = |M|>1 且 u 在每个 m∈M 都有 commit：λx · min_m C(u,m) · (|M|−1)     λx = 0.5
seams    = λd · Σ_{m∈M} Σ_{n∈adj(m)\M} min(C(u,m), C(u,n))                   λd = 0.3
workload = 0.75^(u 被请求、尚未完成的 review 数)；达到 6 个时不是候选
```

- **耦合加分**：改动横跨多个模块时，在所有相关模块都有历史的人最理解模块之间怎么配合。
- **接缝加分**（`deps.py`）：PR 触及 m，候选人在 m 和它的 Maven 依赖邻居 n 两侧都有提交 → 懂这条接缝。
  依赖图来自各 pom 的 reactor 坐标与 `<dependencies>`，丢弃外部依赖，模块间双向邻接。
- **排序键**：`(−score, −commit_score, 账号)`，结果与进程无关。
- **至少推荐 2 个**（`effective_top_n`）：只给一个名字，没有备选。

耦合与接缝加分对命中率没有可测的影响（§8）；保留它们是因为评论里的推荐理由要说得通，
不是因为它们提高了指标。

### 身份归一

- `git log` 只给 `Name <email>`。邮箱 → GitHub 账号经 commits 接口：GitHub 在服务端按提交邮箱关联账号，
  所以 `noreply` 地址、一个人用几个提交名的情况也能对上。
- 提交列表必须带 `sha=<检出提交>`。不带的话接口列的是**默认分支**的提交；PR 打到别的分支时那是另一段历史，
  只在 base 分支上提交的作者会被当成「未关联账号」而丢弃（2026-11-25 修正）。
- 只按邮箱归一，解析不到的作者直接丢弃，不回退成提交名。提交名不是账号：既不能请求 review 也不能 @，
  留下来还会绕过作者过滤（过滤比较的是账号）。
- bot 按 GitHub 的账号类型判定（GraphQL `__typename` / REST `type` 为 `Bot` / `Mannequin`）。
  账号类型拿不到时才用名字启发式：按整词匹配 `bot` / `codecov` / `copilot` / `dependabot` / `renovate`，
  或整个账号是 `github-actions` 这类已知自动化账号。

### 过滤

- PR 作者本人
- bot
- 待审请求 ≥ 6 个的人
- 不活跃：最后一次提交距参考时间超过 `inactive_days`（365）天。窗口同为 365 天时这一条基本不会触发，
  窗口调大后才有意义。
- review 信号里不含作者对自己 PR 的 review：`COMMENTED` 状态常被作者用来行内回复，那是对话不是评审。
  回测的真值同样不含（§5）。

## 4. 输出

每个 PR 一条评论，之后的运行就地编辑它（更早版本留下的中文评论也被识别，就地替换成新的）。
万一有两条——两次运行重叠、各发了一条——下一次运行编辑最新的那条、删掉其余的。
评论用英文写（2026-11-26 起；此前的版本只有中文）：

```markdown
## 🤖 Suggested reviewers

This PR touches `java/common` and `java/tsfile`.

| Reviewer | Score | Why |
|---|---|---|
| @alice | 15.8 | `java/tsfile` 12 commits, 4 reviews · `java/common` 6 commits · **history in every touched module** |
| @bob | 7.4 | `java/tsfile` 16 commits · `java/common` 1 commit · **history in every touched module** |

Reviews requested from @alice and @bob.

<details><summary>How the score is computed</summary>

Commits and reviews in the modules this PR touches, each weighted by a 180-day half-life. A PR that touches several modules adds a bonus for people with history in every one of them, and for people with history on both sides of a dependency between a touched module and its neighbours. People with several reviews waiting rank lower.
</details>
```

表格下面那一行是对 review 请求的**如实汇报**，放在折叠区外面。四种情况：

- 请求成功：`Reviews requested from @alice and @bob.`；已在请求列表里的人另起一句 `Already requested: @carol.`
- 有人请求失败：`Could not request a review from @carol (Reviews may only be requested from collaborators. (HTTP 422));
  add @carol in the Reviewers box.`。非协作者不能被请求，这是 GitHub 的规则。
- 只评论模式（`request-reviewers: false`）：`No review was requested (request-reviewers: false).`
- 试运行（`dry-run: true`）：评论不发，同一句话写进日志，动词换成 `Would request reviews from …`。

证据不足时表格上方多一行低置信提示：最佳候选在触及模块的 commit + review 次数少于 5
（`low_confidence_min_evidence`）。按**次数**而不是分数判断——按分数会被接缝加成和大仓库的高绝对分干扰。
`(root)` 不计入次数，所以只改了模块外文件的 PR 一定带低置信提示；这时提示写的是「PR 不涉及任何模块，
没有模块历史可依」，而不是「0 次提交」。

`workflow_run` 下 action 读的是默认分支。PR 打到别的分支时，表格上方多一行说明读的是哪个分支：
`> ℹ️ Based on \`main\`, not on \`release/2.0\`, the branch this PR targets. The modules and the reviewers are those of \`main\`.`

退出码：0 = 完成，或没有可推荐的对象；1 = GitHub 调用失败，或评论没发出去；2 = 环境变量不合法
（`PR_NUMBER` 不是 PR 号——空的、`0`、`#12`——时在问任何 API 之前就退出，报错里引用原值）。
评论发不出去算失败，不算告警：一次什么都没发却显示成功的运行，和一次成功的运行看起来一样。

## 5. 回测协议（scripts/backtest.py）

```bash
python3 scripts/backtest.py --owner apache --name iotdb --repo /path/to/iotdb \
    --before 2026-11-25T00:00:00Z --scan-prs 200 --max-prs 100
```

- **样本**：`--before` 之前最近更新的 `--scan-prs`（默认 100）个已合并 PR 里，收到过「作者以外真人 review」
  的 PR，最新的在前，最多 `--max-prs`（默认 50）个。创建时间晚于克隆 HEAD 的 PR 不参与（克隆里的历史不够），
  脚本会计数并告警。
- **每个 PR 只用它创建时刻之前的数据**：git 提交的 committer date、review 的提交时间、历史 PR 的创建时间
  都早于它。
- **真值** = 在这个 PR 上留下 review 的、作者以外的真人。
- **指标**：Top-1 = 排第一的推荐在真值里；Top-k = 前 k 个推荐里至少有一个在真值里；
  MRR = 第一个命中的名次倒数之均值。没有任何候选的 PR 按未命中计。区间是 95% Wilson 区间。
- **review 语料**：扫描到的那批已合并 PR。action 实时运行时用的是最近 100 个，所以 tsfile 另跑了
  `--scan-prs 100 --max-prs 50` 以便对齐（§7）。

与 action 的三处差别：负载信号不回溯（拿不到「当时」的待审数）；模块图和依赖图取自克隆 HEAD，而不是 PR 当时的
base 提交；所有 PR 的历史都从默认分支的克隆里读，包括打到发布分支的 PR。

## 6. 仓库事实（2026-11-25 重测）

| | apache/iotdb | apache/tsfile |
|---|---|---|
| 克隆 HEAD | 2026-11-24 | 2026-11-20 |
| 模块 | 54 | 15 |
| Maven 模块间依赖边 | 198 | 4 |
| CODEOWNERS | 无 | 无 |
| workflow 文件 | 18 个，没有分配 reviewer 的 | 15 个，没有分配 reviewer 的 |
| 合并过的 PR | 15,831 | 833 |
| 其中来自 fork | 9,592（61%） | 467（56%） |
| PR 总数 / 打到非默认分支的 | 18,075 / 4,778（26%） | 1,037 / 144 |

tsfile 是多语言 monorepo，近一年（按作者邮箱计）各语言的贡献者：java 17、cpp 14、go 1、python 10。
两个仓库都没有 CODEOWNERS，也没有任何自动分配 reviewer 的 workflow——没有静态信号可以依赖。

review 记录很稀疏。最近更新的 200 个已合并 PR 里：

| | apache/iotdb | apache/tsfile |
|---|---|---|
| review 事件 | 288 | 569 |
| 其中 PR 作者自己的 | 137（48%） | 306（54%） |
| 有「作者以外真人 review」的 PR | 99 | 51 |

也就是说，在这 200 个里，一半（iotdb）到四分之三（tsfile）的 PR 是在没有别人留下正式 review 的情况下
合并的（这里只算 GitHub 的 review 对象，评论里的「+1」不算）。回测只覆盖剩下的那些。

## 7. 回测结果（2026-11-25）

默认参数，`--before 2026-11-25T00:00:00Z --scan-prs 200 --max-prs 100`：

| 仓库 | 样本 | Top-1 | Top-3 | MRR |
|---|---|---|---|---|
| apache/iotdb | 99 | 23%（16–32%） | 77%（68–84%） | 0.487 |
| apache/tsfile | 51 | 57%（43–69%） | 82%（70–90%） | 0.670 |
| 合并 | 150 | 35% | 79% | 0.549 |

tsfile 用 action 的语料量（`--scan-prs 100 --max-prs 50`）：16 个 PR，56%（33–77%）/ 81%（57–93%）/ 0.688。
三次运行都没有「无候选」的 PR。

读这张表时要知道的：

- **Top-1 低、Top-3 高**（iotdb 23% 对 77%）：名单里有人是对的，但排不出唯一的首选。
  用这份名单时看整个名单，别只看第一个名字。
- **tsfile 略高于 iotdb**（82% 对 77%），但两者的区间重叠，这点差异不足以下结论。
- **样本只占已合并 PR 的一半到四分之一**（§6），结论不能外推到没人 review 的 PR 上。
- **tsfile 的样本对 `--scan-prs` 敏感**：最近更新的 100 个里只有 16 个合格，200 个里有 51 个。
  原因没有查；至少说明「最近更新」作为抽样口径不稳定。
- 与 2026-11-05 的旧结果（iotdb 36 个 PR：36% / 75% / 0.528；tsfile 15 个 PR：40% / 53% / 0.444）不可比，
  原因有三：真值不再含作者自评和 bot；样本定义变了、样本量从 36 / 15 变成 99 / 51；评分实现修过几处（§12）。

## 8. 调参（2026-11-25，150 个 PR × 135 组，`scripts/tune.py`）

事件采集一次后冻结，参数组合在内存里重算。下表是每个参数取各值时、对其余参数取平均的 Top-3 命中率：

| 参数 | 取值 → 平均 Top-3 | 读法 |
|---|---|---|
| λr（review 权重） | 0 → 60%，1.0 → 74%，1.5 → 77%，2.5 → 80%，4.0 → 81% | **唯一影响大的参数** |
| 半衰期 | 90 天 → 78%，180 天 → 74%，365 天 → 71% | 越短略好，差距小 |
| λx（耦合加分） | 0 → 75%，0.5 → 74%，1.0 → 74% | 没有影响 |
| λd（接缝加分） | 0 → 76%，0.3 → 75%，0.6 → 73% | 没有影响 |

默认组合（180 天，2.5，0.5，0.3）：79% / 35% / 0.549。135 组里最好的是（90 天，4.0，1.0，0.0）：
85% / 39% / 0.589，但 43 组的 Top-3 不低于默认组合。

**默认参数不改。** 从 135 组里挑最大值有选择偏差——在同一批样本上挑出来的最优值，换一批样本通常回落；
85% 对 79% 只差 9 个 PR，也没有做配对显著性检验。半衰期调短还会让小仓库的候选池变薄。
11-05 的两轮调参（27 组、81 组，87 个 PR）在旧协议下得到的是同一组默认值。

## 9. GitHub 实测记录

**2026-11-05**（apache/tsfile 的一个 fork，本地 action 形态）：

- 本地 action（`uses: ./...`）必须由 workflow 先显式 checkout——action 内部的 checkout 救不了解析阶段。
- 修掉 `(root)` 污染后重测：只在根目录有提交的人跌出前三，在两个涉及模块都有提交的人排到第一。
- 评论就地更新（`synchronize` 不刷屏）。
- 当时记的「request reviewers 在 fork 没有协作者时只告警 ✓」**不成立**：发出去的请求体是字符串
  （`reviewers=a,b`），GitHub 一律回 422；代码只是打了告警，评论却照常写「已自动请求」。11-25 修复（§12）。
- 当时记的「测试痕迹已清理」也不准确：演示 PR（已关闭）和那条评论保留至今，其余测试分支与 PR 已删除。

**2026-11-25**（同一个 fork，修复后的代码）：

- **`pull_request_target` 只在 workflow 文件位于默认分支时触发**。workflow 只在 PR 的 base 分支上时，
  两次事件都没有任何运行；把它放到默认分支后，同一个 PR 的下一次事件就跑了。
- `pull_request_target` 下 `github.sha` / `github.ref` 是默认分支。不指定 `ref` 的 checkout 检出的是默认分支；
  新版 action 检出的是 PR 的 base 提交。`github.event.pull_request.base.sha` 还可能落后于 base 分支顶端
  （实测两者不是同一个提交）。
- 写入：用 `GITHUB_TOKEN` 新建评论、就地编辑、删除都成功。`GITHUB_TOKEN` 调 `/user` 得 403
  （`Resource not accessible by integration`），代码改为按「bot 作者」识别自己发过的评论。
- 请求 reviewer：fork 没有协作者，GitHub 回 422（`Reviews may only be requested from collaborators`）——
  请求体格式已被接受，拒绝的原因换成了协作者权限。评论如实报告了失败。
- 同一条评论反复就地编辑、@ 相同的人：5 次真实运行之后，PR 时间线上新增的事件数为 0。
- 同一仓库分支上的 PR 触发 `pull_request` 时，会把 base 仓库里**所有** workflow 都跑起来：11-05 演示 PR 的
  每次事件都在 fork 里触发了 9 个 workflow（8 个从上游带过来的 CI，加本 action；上游仓库本身没有运行）。
  之后在 fork 上测试，测试分支里先去掉上游的 workflow，11-25 就只触发本 action 了。
- fork 上的 Copilot 自动代码审查会在 PR 转为 ready for review 时被触发一次；`edited` 事件不会触发它。

**2026-11-26**（同一个 fork，推送到 `review-fixes` 分支的版本 `896a82b`，远程形态，按提交 SHA 引用）：

- **按提交 SHA 引用的远程 action，提交只在非默认分支上也能解析**（当时 `main` 还是旧版）。日志里是
  `Download action repository '…/pr-reviewer-recommender@896a82b…' (SHA:896a82b…)`；`actions/checkout` 那一行
  解析出的 SHA 与 `action.yml` 里钉的一致。
- **`pull_request_target` 的三种事件类型都触发了**：非 draft 的 PR `opened`；draft 转 ready 的
  `ready_for_review`；**已关闭 PR 上的 `edited`**。
- 检出的是 PR 的 base 提交而不是默认分支顶端：演示 PR 的两次运行里，默认分支顶端分别是 `a2d44aa8` 和
  `03687b7c`，日志里都是 `HEAD is now at 12e39fe9`（它自己的 base 提交）。
- 旧版本留下的中文标题评论被就地替换：两次运行都是 `updated recommendation comment … in place`，
  PR 上仍然只有一条评论；时间线（REST 口径）在两次编辑后新增 0 条。
- 请求 reviewer 被 GitHub 拒绝（422，非协作者），评论如实写了
  `Could not request a review from … (Reviews may only be requested from collaborators. (HTTP 422)); add … in the Reviewers box.`
- 只评论模式和试运行模式都按预期：前者不发请求；后者的日志是 `dry-run: nothing was posted and no reviewer was requested`。
- Copilot 自动审查在非 draft 的 PR `opened` 时就被触发了一次（11-25 只观察到 `ready_for_review` 会触发）。
- 测试 PR 只用了试运行模式：在 fork 上发一条新评论会 @ 到评论里点名的真实维护者。

**2026-11-26（傍晚）**（同一个 fork，`workflow_run` 写法，骨架模式：两个 workflow 文件与 `workflow-example-*.yml` 相同，
只是把调用 action 的那一步换成了「打印事件 + 暂停」，以便观察链路；action 本身在这种触发器下还没跑过）：

- **listener 不在默认分支上时，signal 跑完了也没有后续**：signal 45798037118、45800775785 之后两分多钟内、
  45804804486 之后 7 分钟内都没有 `workflow_run` 运行。
- **listener 在默认分支上时链路成立**：draft PR 上的一次 push（`synchronize`）→ signal 45801206469 →
  listener 45801231674 → `find` 用只读 token 找到 PR → `recommend`。`find` 用了 4 秒，第一次查就找到。
- **事件内容**：`github.event.workflow_run.head_sha` 是 signal 那次运行的 head 提交，也就是 PR 的 head 提交；
  listener 自己的 `headSha` 是默认分支顶端（45807800849：`364f0c12`）。`workflow_run` 下 `github.event.pull_request` 为 null；
  同仓 PR 的事件里 `workflow_run.pull_requests` 非空（跨仓库的为空，见政策）。
- **`synchronize` 在 draft 上也触发 signal**（45801206469）。
- **旧 head 的运行**：作者隔 10 秒连 push 两次之后，为前一个 head 触发的 listener（45801860307）查了三次、共 22 秒，
  找不到，`recommend` 跳过；为后一个 head 触发的 45801885316 找到并跑完。
- **并发组**：同一个 PR（draft，一打开就转 ready）的两次运行相隔 15 秒到达，先到的那次 `recommend` 已排队、尚未开跑
  （没有任何日志），后到的到达时它被替换为 cancelled（45801443391），后到的 45801481542 跑完。也就是 GitHub 的规则：
  组里一个在跑、一个在排队，新来的顶掉排队的那个；先来的若还没开跑，也算排队中的。
- **signal 文件不在默认分支上时 signal 照样跑**（定义取自 PR 的合并引用）：45804030719、45807775396。
- **打到非默认分支的 PR**：base 分支上有 signal 文件、没有 listener（PR #14）→ signal 45807775396 →
  默认分支上的 listener 45807800849 被触发并找到 #14。base 分支上两个文件都没有（PR #12、#15）→ 没有 signal。
- **有合并冲突的 PR**（PR #13、#16，GitHub 报 `CONFLICTING/DIRTY`）没有 signal。默认分支上的 `pull_request_target`
  示例对它照常触发：45807796851（draft 时跳过），转 ready 之后 45807989434 成功。
- **`pull_request_target` 只看默认分支上有没有这个文件**：文件在默认分支上时，打到任何分支的 PR 都触发
  （45807775729、45807788318、45807796851，三个 draft，都被跳过）；文件只在 PR 的 base 分支上时不触发（11-25 的结论）。
- **跨仓库 PR 造不出来**：GitHub 不允许从父仓库的分支向 fork 开 PR——`gh pr create --repo <fork> --head apache/tsfile:<分支>`
  报 GraphQL「Head sha can't be blank…」，REST 直接调用回 422
  （`{"resource":"PullRequest","field":"head","code":"invalid"}`），compare 接口回 404；同一账号在同一网络上只能有一个 fork。
  所以「fork PR → 上游」这条链路没在 GitHub 上跑过，只有只读验证：搜索按 head SHA 找 apache/iotdb 的 fork PR，20/20。
- 测试脚本第一版有个缺陷（默认分支没切过去），第 4 次运行里「listener 被默认分支上的文件触发」那一步是无效的，
  修掉后第 5 次运行才回答了上面关于非默认分支的三个问题。每次运行结束都核实过：默认分支已恢复、测试 PR 已关闭、
  测试分支已删除。

**在真实 GitHub 上跑过的**：远程形态在 `pull_request_target` 上，`opened` / `ready_for_review` / `edited`
三种事件类型（包括已关闭的 PR），以及打到非默认分支的 PR 和有合并冲突的 PR；按提交 SHA 引用 action；
本地 action 形态在 `pull_request`（同仓 PR）和 `pull_request_target` 上（11-25）；评论的新建（11-25，中文文案）、
就地编辑、替换旧版本的评论；请求被拒的路径；只评论模式；试运行模式；base 提交落后于默认分支时检出与身份扫描的区分性场景；
`workflow_run` 写法的链路（骨架模式，见上），不含调用 action 的那一步。

**没在真实 GitHub 上跑过的**：action 在 `workflow_run` 下的运行；跨仓库 PR（fork → 上游）在 `workflow_run` 下的整条链路
（构造不出来，见上）；请求 reviewer **成功**的路径（fork 没有协作者）；
跨仓库 fork PR + `pull_request` 的只读 403 路径（单个账号构造不出来）；
英文文案下**新建**评论的路径（11-26 的两次真实写入走的都是就地编辑）。
后三条由「真实 `gh` + 假 API」的集成测试覆盖；最后一条与就地编辑只差一个 API 调用。

## 10. v2 / v2.1 的内容（2026-11-05）

### 10.1 Maven 依赖图接缝加成（deps.py）

见 §3「接缝加分」。

### 10.2 Review 负载均衡（reviewlog.fetch_pending_reviews）

实时统计打开的 PR 上的 `requested_reviewers`（REST `/pulls?state=open`）：每个挂起请求对总分乘 0.75，
达到 6 个直接排除。**只在 action 实时运行时生效**——回测的参考时间在过去，「当时的待审数」拿不到。

### 10.3 建议性 CODEOWNERS 生成（scripts/gen_codeowners.py）

按模块衰减权重取前两名作者，输出 CODEOWNERS 格式的建议，低信号模块跳过。它反映的是「近期谁在往各模块提交」，
不了解角色分工，会随最近的提交变化，只供维护者参考。

### 10.4 人工核对（2026-11-05）

对 9 个代表性案例逐个核对了推荐和实际 reviewer：

- 一部分未命中是真值的噪声：实际 reviewer 是临时兜底的人，或近期在该模块几乎没有提交的人。
- 据此做的产品决定：**至少推荐 2 个 reviewer**；冷模块加低置信标注。
- **踩坑**：低置信最初按总分判断，被两个问题打脸——接缝加成把冷模块的分数抬高，小仓库的总分又天然偏低，
  两头都判错。改成**证据计数**（最佳候选在触及模块的 commit + review 次数 < 5）后，它对仓库规模、
  衰减窗口、加权参数都不敏感。

## 11. 局限 / 待办

- **调参有选择偏差**：默认参数来自在同一批样本上的网格，没有做配对显著性检验（§8）。
- **没在真实 GitHub 上跑过的路径**（§9 末尾）：action 在 `workflow_run` 下的运行；跨仓库 PR 在 `workflow_run` 下的
  整条链路（GitHub 不允许从父仓库的分支向 fork 开 PR，构造不出来，只有只读验证）；另有三条只有集成测试覆盖。
- **本地 action 形态要求 base 分支上已经有 action 目录**。在 action 加入之前切出去的发布分支没有它，
  这些分支上的 PR 要用远程形态。iotdb 有 26% 的 PR 打到非默认分支。
- **`workflow_run` 写法下，历史和模块图一律取自默认分支**（§12.2）：打到发布分支的 PR 也按默认分支的历史推荐；
  `pull_request_target` 下读的则是 PR 的 base 分支。ASF 政策规定这种 workflow 只能检出默认分支，所以没有去检出 PR 的
  base 分支，而是让 action 把读的是哪个分支写进评论（§4）。布局与默认分支不同的分支上，文件会落到所有模块之外，
  推荐恒为低置信：iotdb 的 `rel/0.12`–`rel/1.1` 是 `server/` 而 master 是 `iotdb-core/`，2026-11-26 打到这四个分支的
  9 个打开 PR 里，8 个的全部文件在 master 的模块之外（都打开于 2021–2023 年）。`dev/1.3`、`rel/1.2` 与 master 同构。
- **`workflow_run` 写法下，有合并冲突的 PR 得不到推荐**（§12.2）：GitHub 不为冲突的 PR 跑任何 `pull_request`
  workflow（fork 上实测两次），所以没有 signal；作者解掉冲突并 push 之后才有。iotdb 2026-11-26 的 326 个打开 PR 里
  187 个冲突，近 90 天打开的 104 个里 27 个。`pull_request_target` 不受影响（fork 上实测：冲突的 PR 转 ready 后照常运行）。
  这是 `workflow_run` 写法对 iotdb 的主要缺口。补救办法（定时对可合并的 PR 补跑、评论里的斜杠命令）没有实现，待定。
- **signal 文件要在每一个接收 PR 的分支上**（§12.2）：文件只在默认分支上时，打到别的分支的 PR 没有 signal（fork 上实测）；
  文件到位之前，push 也不会产生 signal。
- **`workflow_run` 写法下，推荐取决于 PR 自己的 signal 跑不跑**（§12.2）：signal 不跑，特权 workflow 就不触发。
  iotdb 2026-11-26 来自 fork、作者非成员的 161 个打开 PR 里，60 个在当前 head 上有 workflow 运行记录（最近打开的 46 个里
  29 个立刻开跑，8 个等了 10 分钟到 14 小时）；101 个没有，其中 60 个有合并冲突（上一条），40 个可合并（32 个打开于
  2026 年之前，另 8 个打开于 2026 年、原因没有查明），1 个 GitHub 没有报告合并状态。`pull_request_target` 不受批准影响，
  这是它相对 `workflow_run` 的一处实打实的优势。老 PR 在任何触发方式下都要有一个新事件才会被推荐，这一点上两种写法没有差别。
- **两个 PR 共用一个 head 提交时不推荐**（§12.2）：一个分支开到两个 base 分支，`workflow_run` 写法不知道是哪个触发的，
  两个都不写。iotdb 打开的 PR 里没有这种情形（2026-11-26）。
- **搜索索引迟于第三次查找时没有推荐**：查找问三次、间隔 10 秒；都落空的话这次运行以提示结束，下一次 push 会带来推荐。
  fork 上的五次查找都是第一次就找到。
- **回测的简化**：历史统一从默认分支的克隆里读，模块图和依赖图取自克隆 HEAD，负载信号不回溯（§5）。
  对打到发布分支的 PR，action 实际读的是 base 分支的历史，与此略有差别，差别大小没有量化。
- **按时间戳防泄漏有其边界**：提交按 committer date 截断，squash / rebase 合入的提交在合并前不可见；
  但以 merge commit 合入、未被重写的分支提交，会按它当初的提交时间出现，早于它进入 base 分支的时间。
- **只能请求协作者**。推荐对象通常有提交记录，多半是协作者；偶尔有提交很多的外部贡献者，
  GitHub 会拒绝请求（422），评论里会写明。
- **参考时间固定为 PR 创建时刻**。之后由 `synchronize` 触发的重算只随变更的文件变化，不看 PR 打开之后的新提交。
- `fetch-depth: 0` 在 iotdb 这类大仓库上偏重。
- merge 与 squash：squash 合并保留原作者，作者归因不受影响。
- 只有一位贡献者的模块（tsfile 的 go）退化为「推荐唯一的那个人」，这正是对的行为。

## 12. 2026-11-25 代码审查与修复

| # | 问题 | 后果 | 修复 | 验证 |
|---|---|---|---|---|
| 1 | 请求体发成了字符串（`reviewers=a,b`） | 自动请求 reviewer 从未成功过；评论却写「已自动请求」 | 逐人 `reviewers[]=<login>`；先请求再写评论，评论如实报告每个人的结果 | 真实 GitHub：422 的原因变为「非协作者」；真实 `gh` + 假 API 的测试 |
| 2 | 只读 token 下的 403 未被捕获；评论发不出去时运行仍算成功 | 静默失败 | 评论失败 → exit 1 并给出原因；新增 `request-reviewers: false`（只评论） | 注入 403 的测试；真实 GitHub 上的只评论模式 |
| 3 | review 信号与回测真值计入作者自评 | 一半左右的 review 事件（§6）是对话而不是评审 | 排除作者自评；bot 按账号类型判定 | 单测；回测重跑 |
| 4 | 回测数字不可复现，三处文档口径不一 | 文档不可信 | 样本定义写进脚本输出；带日期、样本量、区间重跑；三处统一 | 存档日志（§7） |
| 5 | 身份归一按名字兜底；bot 提交进入索引 | 张冠李戴；@ 不到人 | 只按邮箱；解析不到即丢弃；bot 按账号类型排除 | 单测 |
| 6 | 身份扫描固定扫默认分支 | PR 打到别的分支时，作者被误判为未关联而丢弃 | `commits?sha=<检出提交>` | 单测；真实 GitHub 的区分性场景（丢弃 1 → 0） |
| 7 | 耦合加分泄漏到没触及的模块；大 PR 文件列表被截断在 100 个；评论列表不分页；按集合迭代导致评论不稳定；`distribution` 模块被吞；locale 依赖运行环境 | 排名与评论文案不确定或出错 | 逐项修复；多哈希种子的确定性回归测试 | 单测 |
| 8 | action 在 `pull_request_target` 下检出的是默认分支 | 打到非默认分支的 PR 读错历史 | 检出 `base.sha`、`persist-credentials: false`；README 与示例 workflow 改为 `pull_request_target`；action 内部的 `actions/checkout` 固定到提交 SHA（带写权限的 job 里不该有可变的代码来源） | 真实 GitHub 的运行日志 |

测试：129 个。其中一组用真实的 `gh` CLI 对着进程内的假 GitHub 跑完整的 action 流程，
覆盖请求 reviewer 的成功、已被请求、失败三种结果，评论的新建、就地更新、去重（编辑最新的一条、删除旧的），
`PR_NUMBER` 不合法时的报错，以及「读的分支不是 PR 的目标分支」时评论里的说明行；另一个测试守着 `action.yml` 里
与权限有关的几项（只检出 base 一侧、不保留凭据、checkout 固定到提交 SHA、每个输入都接到了环境变量上、
`BASE_REF` 的表达式）；还有一组守着三个 workflow 文件（§12.2）：短的块逐行整块比较——权限、表达式、步骤都加不进去——
并用替身 `gh` 在 `bash -e` 下真的执行查找 PR 的那段脚本，替身记下每次调用的完整参数。

### 12.1 2026-11-26 补充：评论改为英文

- 评论正文由中文改为英文，标题由 `## 🤖 Reviewer 推荐` 改为 `## 🤖 Suggested reviewers`。查找「自己发过的评论」
  时两个标题都认，所以旧版本留下的中文评论在重跑时会被就地替换，不会多出一条。
- `workflow-example.yml` 的注释一并改为英文（非注释行没变）。本文件、命令行输出和脚本的输出仍是中文。
- 改写英文时发现一处中文版就有的措辞问题：只改了模块外文件的 PR，低置信提示写的是「最佳候选仅 0 次
  commit/review 记录」——`(root)` 不计入证据数，所以这个数恒为 0，读起来像「没人提交过」。现在这种 PR 的提示
  写的是「PR 不涉及任何模块，没有模块历史可依」。
- 折叠区里的评分说明补上了负载一项（待审请求多的人排名靠后），此前只提了 commit、review 和跨模块加分。
- README 里的评论样例由测试对着代码输出逐字比对（`test_readme_shows_what_the_action_renders`），
  改了渲染代码而忘了改文档会让测试失败。
- 这一版在 2026-11-26 于真实 GitHub 上跑过，记录见 §9 末尾。

### 12.2 2026-11-26 补充：`workflow_run` 写法（ASF 仓库不允许 `pull_request_target`）

ASF 的 GitHub Actions 政策（https://infra.apache.org/github-actions-policy.html）规定：「You MUST NOT use
pull_request_target as a trigger on ANY action that exports ANY confidential credentials or tokens such as
GITHUB_TOKEN」，「From November 2026, the pull_request_target trigger is disabled for ASF repositories」。GitHub 自己
也从 2026-12-02 起在所有公开仓库里默认封锁这个事件，除非仓库的 Actions event policy 显式允许
（https://github.blog/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/）。所以
`pull_request_target` 的写法部署不到 apache/iotdb、apache/tsfile。政策给的替代写法是把工作拆成两个 workflow，
`workflow-example-signal.yml` 和 `workflow-example-workflow-run.yml` 就是它们。

**两个文件，放在两个地方。**

- **signal workflow**（`reviewer-signal.yml`）：`pull_request` 触发，types 为 `opened`、`ready_for_review`、`synchronize`；
  `permissions: {}`，不检出任何东西，只跑一个 echo，跑完即止。它的定义取自触发它的 PR（合并引用），所以 PR 作者可以改它——
  它什么都不持有，改了也拿不到什么。**它要放在每一个接收 PR 的分支上**：`pull_request` 的定义取自合并引用（base 分支 + PR），
  文件只在默认分支上时，打到别的分支的 PR 没有 signal（§9）。
- **特权 workflow**（`reviewer-recommend.yml`）：`workflow_run` 触发，**只放在默认分支上**（GitHub 只从默认分支运行它；
  文件不在默认分支上时事件不触发）。顶层 `permissions: {}`，两个 job：
  - `find`（`pull-requests: read`，`timeout-minutes: 5`）：`if:` 只有两条——由 `pull_request` 启动、且 `conclusion` 为
    `success` 的 signal 运行；只有一个 step，把 `head_sha` 经 `env:` 送进 shell，校验是 40 位十六进制后，用只读 token
    调 `gh pr list` 找 PR，把 PR 号写进 `$GITHUB_OUTPUT`。这个 job 不检出任何东西，不用任何 action。
  - `recommend`（`needs: find`，`if: needs.find.outputs.number != ''`，`contents: read` + `pull-requests: write`，
    `timeout-minutes: 15`）：只有一个 step，调用远程 action。按 PR 号设并发组，`cancel-in-progress: false`。
- **事件里只取三个字段**：`event`、`conclusion` 用来决定跑不跑（在 `if:` 里）；`head_sha` 用来找 PR——它由 GitHub 设置，
  PR 伪造不了。没有任何事件值被插进 `run:` 脚本。`workflow_run` 事件里没有 PR：`github.event.pull_request` 为 null，
  对 fork PR `pull_requests` 数组也是空的（政策原话），所以 PR 只能通过 API 找。

**为什么拆成两个 job**：并发组要按 PR 号来设，而 PR 号要到 `find` 里查出来才知道；带写权限的 job 又必须排在 `find` 之后。
不拆就没有并发组，「draft 一打开就转 ready」的两次运行会重叠，各自都没看到对方的评论、各发一条。并发组设在 job 级
（组名引用 `needs.find.outputs.number`）。fork 上实测（§9）：同一 PR 的两次运行相隔 15 秒到达，先到的那次 `recommend`
已排队、尚未开跑，后到的到达时它被替换为 cancelled，后到的跑完。按机制推断，被顶掉的运行总会被同一个 head 或更新的 head
的运行取代：旧 head 的运行在 `find` 那一步就找不到 PR（PR 的 head 已经前进了），进不了并发组。

**查找 PR 的脚本**（相对政策示例的改动）：

- **去掉 `| head -n1` 管道**，由 jq 取结果。`run:` 不写 `shell:` 时 GitHub 用的是 `bash -e`，没有 pipefail：
  `gh … | head -n1` 在查询失败时这一步照样成功、PR 号为空，与「作者又 push 了」无法区分，推荐就这样静默跳过。
  现在查询失败会让这一步失败。把政策原文的那三行换进示例文件跑测试可以复现：这一步以退出码 0 结束，PR 号为空。
- **恰好一个才取**（`if length == 1 then .[0].number else empty end`）。两个打开的 PR 可以共用一个 head 提交（一个分支
  开到两个 base 分支），而 `workflow_run.pull_requests` 对 fork PR 是空的，没法知道是哪个触发的；这时两个都不写，
  评论不能落到另一个 PR 上。iotdb 打开的 PR 里没有共用 head 的（2026-11-26）。
- **`--limit 100`**。搜索按匹配度排序，默认只列 30 条；带上这个 head 提交的那个 PR 不一定排在前面。
- **空结果时隔 10 秒再查，最多三次**。signal 几秒就跑完，查找发生在事件之后十几到几十秒，搜索索引未必已经列出这个提交；
  而空结果本身也是「作者又 push 了」的正常情形，所以多问两次的代价只是这种情形下多等 20 秒。2026-11-26 在四个繁忙的
  公开仓库（NixOS/nixpkgs、microsoft/vscode、home-assistant/core、apache/arrow）上只读监视了 12 分钟里的 7 个新开 PR：
  第一次检查（PR 打开后 7–32 秒）时搜索全部找得到，没有测到延迟。重试是保险，不是实测出来的必要条件。fork 上的五次
  查找都是在第一次就找到（`find` 4 秒）；旧 head 的那一次查满三次、共 22 秒后放弃。

查找用的是 GitHub 的搜索（`gh pr list --search <sha>`，政策示例的写法）。曾想换成不依赖搜索索引的「按提交列出关联 PR」
接口（`GET /commits/<sha>/pulls`），在 apache/iotdb 上实测不行：打开的 PR 里，同仓分支的 20/20 返回，**来自 fork 的 0/20
返回**（都是空数组）；搜索两种都是 20/20。已关闭的 fork PR 另测 12 个：该接口返回 9 个（没返回的 3 个都未合并），
搜索返回 11 个。

形态定为**远程 action**，钉到完整提交 SHA（ASF 要求外部 action 钉到项目评审过的提交）。README 和示例里只保留远程形态；
`workflow-example.yml` 里的本地形态（vendored）作为注释保留，其中 `actions/checkout` 同样钉到提交 SHA——那一步运行在
持有写 token 的 job 里。

action 一侧的改动：

- 新增可选输入 `pull-request-number`：`workflow_run` 事件里没有 PR，只能由 workflow 传入；不传时仍取事件里的 PR 号
  （`inputs.pull-request-number || github.event.pull_request.number`）。这个表达式按 GitHub 的规则只把空串当作「没传」，
  所以 `0`、`#12`、空格都会压过事件里的 PR 号；action 入口对这类值报错并退出（2），在问任何 API 之前。
- 新增环境变量 `BASE_REF`（`github.event.pull_request.base.ref || github.ref_name`）：盘上检出的是哪个分支。它和 PR 的目标
  分支不同时，日志里说明，评论的表格上方多一行（§4）。
- checkout 的 `ref` 改为 `github.event.pull_request.base.sha || github.ref`：`pull_request_target` 下仍是 PR 的 base 提交；
  `workflow_run` 下事件里没有 PR，落到默认分支——也是这种 workflow 唯一允许检出的分支。
- draft 判断挪进 action（读 API 的 `draft` 字段，命中就退出、什么都不写）。signal workflow 里的 draft 标志来自 PR 自己，不可信。
- 评论去重：发评论前列出自己留下的旧评论（按标题里的标记和作者），有就就地编辑最新的一条，其余的删掉；删除失败只告警，
  不让一次成功的推荐因为清理失败而失败。这是并发组之外的又一层保险。

行为上的变化及其规模见 §11：有合并冲突的 PR 得不到推荐；signal 文件要在每一个接收 PR 的分支上；推荐取决于 signal 跑不跑；
打到非默认分支的 PR 按默认分支的历史和布局推荐。

部署相关的事实（2026-11-26 实测）：

- `pull_request_target` 在 ASF 仓库里技术上还没全停：当天 kafka、lucene、superset、camel、beam 等仓库仍有该事件的运行。
  iotdb 的 18 个 workflow 都不用它，最后一个（`greetings.yml`）在 2026-02-24 被删。
- iotdb 全量检出在 runner 上约 22–28 秒（取自它自己的 workflow），有 326 个打开的 PR（11-25 数到 321 个）。

核对政策页面时踩的坑：网页阅读器的 Markdown 转换把「A safer replacement for pull_request_target」整节丢了，
一度以为之前看到的条文是编造的。这类条文要以 curl 取回的原始 HTML 为准。

### 12.3 2026-11-26 两路审查的发现与处理

写法定为远程 action 之后，分支上的提交（`ae218dc`）先交本地的 Codex 审了一轮，又做了一轮代码审查，然后按发现逐条修改。
「处理」一栏都是已完成的；fork 上的实测见 §9。之后每一轮的结论追加在下面。

**Codex，第一轮**（常规审查；结论 `needs-attention`，5 条）：

| # | 发现 | 处理 |
|---|---|---|
| 1 | 查找取 `[0]`：两个 PR 共用一个 head 提交时，评论可能落到另一个 PR 上 | 恰好一个才取，否则两个都不写；测试覆盖 |
| 2 | signal 没有 `synchronize`；有合并冲突的 PR 不触发 `pull_request` | 加上 `synchronize`；合并冲突写进文档，并在 iotdb 上数了规模（§11） |
| 3 | signal 文件只在默认分支上时，打到发布分支的 PR 没有 signal | 文档与文件头改为「特权 workflow 只放默认分支；signal 放在每一个接收 PR 的分支上」；在 fork 上实测两种情形 |
| 4 | draft 的 `opened` 与 `ready_for_review` 两次运行重叠，先查后写不原子，会各发一条评论 | 拆成 `find` + `recommend` 两个 job，按 PR 号设并发组；action 再去重一次；在 fork 上实测并发组生效 |
| 5 | 漏了 GitHub 自 2026-12-02 起对 `pull_request_target` 的默认封锁 | README 和本文件补上 |

**代码审查（Claude），同一提交**（14 条，按严重度）：

| # | 发现 | 处理 |
|---|---|---|
| 1 | 重要：signal 的定义取自合并引用，只在默认分支上时打到别的分支的 PR 没有 signal | 同 Codex 第 3 条 |
| 2 | 重要：「每个 PR 都会启动第一个 workflow」不成立，冲突的 PR 不会 | 改掉措辞；数量写进 README 与 §11 |
| 3 | 重要：signal 没有 `synchronize` | 同 Codex 第 2 条 |
| 4 | 重要：`workflow_run` 下模块图取自默认分支，布局不同的分支上恒为低置信，而读的人不知道 | 新增 `BASE_REF`，评论里说明读的是哪个分支；在 iotdb 上数了受影响的 PR（§11） |
| 5 | 重要：「这一版已在 GitHub 上跑过」说的是 `896a82b`，不是分支上的提交；「没跑过」清单缺 `workflow_run` 整条链路 | README 写明提交号，链路拆开逐项写 |
| 6 | `isdigit()` 对 `²` 为真，`int()` 却会抛异常 | 改用 `isdecimal()`；加测试 |
| 7 | 查找取 `[0]` | 同 Codex 第 1 条 |
| 8 | 测试替身不读参数，查找命令改了也发现不了 | 替身记下每次调用的完整参数并逐项断言 |
| 9 | 把「没有运行记录」全部归因于等批准 | 用全量测量重写归因（§11） |
| 10 | 加入这两个文件的 PR 自己也会跑一次 signal | README 加一句说明 |
| 11 | `\|\|` 只把空串当假，`' '`、`'0'`、`'#12'` 会压过事件里的 PR 号 | action 入口对这三类值分别报错；加测试 |
| 12 | `action.yml` 的接线断言太宽 | 改为逐项精确断言（7 个环境变量、6 个输入） |
| 13 | 没有并发组；action 自己不去重 | 同 Codex 第 4 条；action 编辑最新的一条、删除旧的 |
| 14 | 事件字段的正则可以被绕过 | `test_workflows.py` 重写：短块逐行比较，表达式逐个列出，`github.event` 计数 |
| — | 查找命令没写 `--limit` | 加 `--limit 100`；写进测试 |

另外做了一次变异检查（脚本没有入库）：对三个 workflow 文件、`action.yml`、`action.py` 和 README 里的代码块逐处改动
67 处，每一处都有测试失败。第一遍有一处漏网：`workflow-example.yml` 里注释掉的 vendored 形态把 `actions/checkout`
换成不带提交号的写法，没有测试失败。它是要被人照抄进带写权限的 job 的，所以补了一个测试，守着它的提交号与
`action.yml` 用的是同一个，README 里那一段也一样。
