# PR Reviewer 自动推荐引擎 — 设计文档

> 目标：为 apache/iotdb 与 apache/tsfile 提供 GitHub Action，PR 打开时基于「涉及模块 + 模块关系 + 历史专长」自动推荐并请求 reviewer。
> 形态：GitHub Action（Python，零第三方依赖，API 走 runner 自带的 `gh` CLI）
> 版本：2026-11-27 修订（v1、v2、v2.1 完成于 2026-11-05；相对 v2.1 的改动见 §12）

## 1. 数据流

```
触发，二选一：
  A. pull_request_target: opened / ready_for_review / reopened（可选 synchronize）。workflow 文件必须在默认分支上。
  B. workflow_run（§12.2）：先由 pull_request 触发的 signal workflow 跑完——它没有权限、不检出、
     只 echo——再由它触发带写权限的 workflow。带写权限的那个必须在默认分支上，signal 要在每一个
     接收 PR 的分支上。ASF 的仓库只允许这一种。两种写法都不带 edited（§11）。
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
      ├─ GraphQL：这个 PR 的评论里哪些是本 action 的（GitHub 说 token 写的 + 本 action 的标题 + 末尾的记录行，
      │     §12.4）——在写任何东西之前读
      ├─ 打分 + 过滤（写之前把 PR 再读一遍：已关闭、又变回 draft 就什么都不写；head、目标分支或目标分支的顶端变了
      │     就按新的重读，文件最多读五遍，每一遍读完都变了就什么都不写、以 1 退出，§12.5、§12.7）
      │     读的分支不是 PR 现在的目标分支时（pull_request / pull_request_target 下），不请求 reviewer（§12.7）
      ├─ REST：这个 PR 上已经提交过 review 的人——读完文件之后、第一次写之前才读：读文件的过程中提交的 review
      │     会让作者离开 PR 的请求列表，在更早的时候读，会把刚 review 过的人再请求一次（§12.5）
      │     只评论模式下，只有此前的运行留下过没确认的请求、要核实它落没落地时才读（§12.6）
      ├─ POST requested_reviewers：逐人请求，每人每个 PR 只请求一次、总共不超过 top-n，记下每个人的结果
      │     名额只看一处（Requests.record）：之前运行请求过的和这次运行请求的算在一起（§12.5）
      │     应答不明时先读 PR 的请求列表，人在列表上就不重发（§12.5）
      │     列表也读不到的，算「没确认」：不声称请求成功，但占一个名额，记录行里另记一节（§12.6）
      │     重试被拒、而此前有一次应答不明的，同样先对账（§12.7）
      └─ 评论（新建，或就地更新本 action 的那一条）：推荐表 + 请求结果 + 记录行
            评论没写成而这次已经请求过人时，日志里写下请求了谁、哪些请求没确认落地（§12.6）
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

时间衰减：`w = 2^(−Δ天 / HL)`，半衰期 HL = 180 天。参考时间 = PR 创建时刻（回测时以它截断晚于它的数据，边界见 §11）。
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

每个 PR 一条评论，之后的运行就地编辑它。哪一条是本 action 的，不由「谁写的」或「能不能编辑」来猜
（§12.4）：只有 GitHub 回答「是 token 所属账号写的」、标题是本 action 的标题、并且末尾有本 action 写的记录行的评论，
才会被编辑或删除。更早版本留下的评论（2026-11-26 之前的中文版，以及同日改成英文但还没有记录行的那几版）没有记录行，
不动它，另发一条新的，日志里说明是哪一条。
万一有两条——两次运行重叠、各发了一条——下一次运行编辑最新的那条、删掉本 action 的其余几条。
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

<!-- pr-reviewer-recommender requested: alice,bob -->
```

表格下面那一行是对 review 请求的**如实汇报**，放在折叠区外面：

- 请求成功：`Reviews requested from @alice and @bob.`；已在请求列表里的人另起一句 `Already requested: @carol.`
- 这次没再请求的人，各有一句：已经提交过 review 的 `Already reviewed: @dan.`；本 action 以前请求过的
  `Asked before on this pull request, and not asked again: @erin.`；因为本 action 在这个 PR 上已经请求满 `top-n` 个的
  `Not asked, as this action asks at most 3 reviewers per pull request: @frank.`
- 有人请求失败：`Could not request a review from @carol (Reviews may only be requested from collaborators. (HTTP 422));
  add @carol in the Reviewers box.`。非协作者不能被请求，这是 GitHub 的规则。被拒的人不由排名靠后的人顶替：
  表格在请求之前就定了，换上来的人不在表里（§11）。
- 有请求不知道到没到 GitHub：`It is not known whether the review request for @grace reached GitHub (injected 502 (HTTP 502));
  add @grace in the Reviewers box.`。这样的请求占一个名额，不顶替、也不重发（§12.6）。
- 只评论模式（`request-reviewers: false`）：`No review was requested (request-reviewers: false).`
- 试运行（`dry-run: true`）：评论不发，同一句话写进日志，动词换成 `Would request reviews from …`。

- 盘上读的分支不是 PR 现在的目标分支（改打到另一个分支之后重跑 job，§11）：不请求 reviewer，这一行写
  `No review was requested on this run: the reviewers above were chosen for \`main\`, and the pull request targets
  \`release/2.0\` (see the note above). Add them in the Reviewers box if they fit the change.`（§12.7）
最后一行是 HTML 注释，GitHub 不显示。它有两个用处：把本 action 的评论与别的（同一账号、同一标题下）区分开；
记下本 action 在这个 PR 上请求过谁——review 一提交，请求就从 PR 的请求列表上消失，没有这一行，下一次 push 会再请求一遍。
没能请求（GitHub 拒绝）的人不写进去。不知道到没到 GitHub 的请求另记一节：`requested: alice,bob; unconfirmed: grace -->
——它不算「请求过」，但占一个名额，下一次运行核实之后才改记（§12.6）。评论被人删掉，这份记录也就没了，那个人可能被再请求一次。

**每个 reviewer 每个 PR 只请求一次，并且本 action 在一个 PR 上请求的总数不超过 `top-n`**（2026-11-26 起，§12.4）。
这是策略上的变化：`synchronize` 之后重算，只会补充这个 PR 上还没出现过的名字。
两个保证依据的都是这一行记录：评论没写成的那次运行请求过的人不在记录里（§11），下一次运行也不把他们算进名额。
没确认落地的请求是例外：只要评论写成了，它就占着名额，哪怕它其实落了地（§12.6）。
评论提示之后被人手动加进 Reviewers 框的，也一样算请求过、从此占一个名额：action 只看人在不在请求列表上，
分不清是谁请求的（§12.7）。

证据不足时表格上方多一行低置信提示：最佳候选在触及模块的 commit + review 次数少于 5
（`low_confidence_min_evidence`）。按**次数**而不是分数判断——按分数会被接缝加成和大仓库的高绝对分干扰。
`(root)` 不计入次数，所以只改了模块外文件的 PR 一定带低置信提示；这时提示写的是「PR 不涉及任何模块，
没有模块历史可依」，而不是「0 次提交」。

`workflow_run` 下 action 读的是默认分支。PR 打到别的分支时，表格上方多一行说明读的是哪个分支：
`> ℹ️ Based on \`main\`, not on \`release/2.0\`, the branch this PR targets: the modules and the commit history are those of \`main\`. The review records are those of the whole repository.`

退出码：0 = 完成，没有可推荐的对象，或者 PR 已经关闭或又变回了 draft（读到 `state` 为 `closed`、`draft` 为真时什么都不写）；
1 = GitHub 调用失败，评论没发出去，或者有一个答案不能照着往下写——API 报回的 `state` 既不是 `open` 也不是 `closed`
（当成已关闭会一声不响地跳过推荐，当成打开则会写入）、head 提交不是 40 位十六进制（就分不清打分时的 PR 和写入时的 PR
是不是同一个）、文件读的过程中 PR 五遍读完都换了 head、目标分支或目标分支的顶端（见下）、PR 的目标分支已经不在了
（404）或者它的顶端读回来不是 40 位十六进制——顶端读不准，就看不出它动没动（§12.7）、GitHub 没有回答评论是谁写的、
评论的下一页说还有而没说从哪里接着读（再问只会得到同一页）、连续三次不知道一次编辑落没落地（接着做只能是另发一条，
而编辑其实落地了就是两条评论）、新建评论的应答不明而评论列表读不到（重发可能变成两条）、请求某个 reviewer 的应答不明
而请求列表读不到（评论里无论写「已请求」还是写「没能请求」都可能写错，所以什么都不写）；
2 = 环境变量不合法（`PR_NUMBER` 不是 PR 号——
空的、带前导零的、`0`、`#12`、非 ASCII 数字、超过 12 位——时在问任何 API 之前就退出，报错里引用原值）。
评论发不出去算失败，不算告警：一次什么都没发却显示成功的运行，和一次成功的运行看起来一样。

PR 在文件被读的过程中换了 head、换了目标分支，或者目标分支的顶端动了，就按新的重读。最后一种（2026-11-27 起，§12.7）
是为叠在另一个 PR 上的 PR 准备的：下面那个在这段时间里合并了，diff 就换了一份。顶端每读一遍 PR 就读一次，只对打开着的 PR 读。
文件最多读五遍（`READS = 5`）：前四遍读完都变了就再读一遍，
第五遍读完还是变了就不再重来，什么都不写，以 1 退出（2026-11-27 起；此前读三遍，第三遍仍变就以 0 退出）。
不重来是因为不保证还有下一次运行：`pull_request_target` 的示例不带 `synchronize`，两种写法都不带 `edited`。
带着成功退出，这次运行就是这个 PR 上的最后一句。最后一次读和写之间那一段时间里的 push 抓不到。
读到的文件是空的、或者没有人可推荐时也一样：PR 再读一遍，已关闭就什么都不写，有了新 head 就按新的重读（§12.6）。

## 5. 回测协议（scripts/backtest.py）

```bash
python3 scripts/backtest.py --owner apache --name iotdb --repo /path/to/iotdb \
    --before 2026-11-25T00:00:00Z --scan-prs 200 --max-prs 100
```

- **样本**：`--before` 之前最近更新的 `--scan-prs`（默认 100）个已合并 PR 里，收到过「作者以外真人 review」
  的 PR，最新的在前，最多 `--max-prs`（默认 50）个。创建时间晚于克隆 HEAD 的 PR 不参与（克隆里的历史不够），
  脚本会计数并告警。
- **每个 PR 只用它创建时刻之前的数据**：git 提交的 committer date、review 的提交时间、历史 PR 的创建时间
  都早于它。这是按时间戳截断，边界见 §11。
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

**2026-11-26（夜）**——两件事。一件在笔记本电脑上做，只读，不是在 GitHub 上运行；另一件是 fork 上的一次探针运行。

- **新查找脚本在上游真实运行上的结果**。脚本从 `workflow-example-workflow-run.yml` 里逐字取出，对 apache/tsfile 和
  apache/iotdb 各 12 个由 fork PR 启动的 signal 运行（每个仓库这类运行里最新的 12 个）执行，传入的是运行号和 head 提交。
  12 个给出 PR 号（tsfile 5 个、iotdb 7 个），逐个与 PR 一侧的记录核对，全部一致：都来自其他仓库，head 提交、分支、
  head 仓库与这次运行的记录相同，PR 打开着，这次运行在 PR 最后一个提交的检查列表里。其余 12 个不给 PR 号，原因逐个查过：
  6 个的 PR 此后又有 push（搜索仍列出那个 PR，但它的 head 已经不是这次运行的）；4 个搜索列 0 条（当时记作「提交已经不在任何 PR 里」，其实只说明搜索没列出它）；
  2 个的 PR（tsfile #1155、iotdb #19421）在这次运行创建之后被合并——脚本答 `closed`，什么都不推荐。脚本每次都以 0 退出。
  这说明的是脚本在真实数据上的行为，不是 workflow 在 GitHub 上的运行。
- **字段之间的分隔符换成 `U+001F` 之后（§12.5），在 2026-11-27 又跑了一遍**，还是这两个仓库各自最新的 12 个运行，脚本仍是
  逐字取出（89 行）。结果与换之前逐个相同：tsfile 5 个、iotdb 7 个给出 PR 号，与 PR 一侧的记录全部一致；10 个答「没有」
  （6 个搜索列 1 条，是此后又有 push 的；4 个列 0 条），2 个答 `closed`（tsfile #1155、iotdb #19421）。每次都以 0 退出。
  这 24 个运行的搜索一共列出 20 个 PR（tsfile 8 个、iotdb 12 个），其中 2 个是已合并的，都带着 head 仓库，没有碰到空字段；
  空字段的情形只有测试覆盖（§12.5）。
- **查找按打开时间排除之后（§12.6），在 2026-11-27 又跑了一遍**，还是这两个仓库各自最新的 12 个运行，脚本仍是逐字取出
  （94 行；搜索多列了每个 PR 的 `createdAt`）。结果逐个相同：tsfile 5 个、iotdb 7 个给出 PR 号，12 个的打开时间都不晚于这次运行的
  创建时间，与 PR 一侧的记录全部一致；10 个答「没有」，2 个答 `closed`。搜索列出的这 20 个 PR 没有一个是在运行创建之后打开的，
  所以这条规则在这份样本上没有改变任何答案；规则本身只有测试覆盖。每次都以 0 退出。
- **fork PR 的 `pull_request` 运行，运行对象的 `pull_requests` 为空**（两个仓库共 21 个运行；同仓 PR 的才非空），
  与政策所说的一致。所以查找不从事件或运行对象里取 PR。
- **写 token 能做什么**（探针运行 45840998152，job 的权限是 `contents: read` + `pull-requests: write`，与 action 所在的 job 相同；
  这个 job 在后面的另一步里失败了，下面这些行都已在它的日志里）：用 `GITHUB_TOKEN` 写的评论，作者是 `github-actions[bot]`；
  GraphQL 的 `viewerDidAuthor` 对它写的两条是 `true`，对另一个账号写的一条是 `false`；`viewer.login` 是 `github-actions[bot]`；
  **工作流 token 编辑、删除另一个账号写的评论都成功**。评论正文经 API 取回与发出的逐字节相同（含末尾没有换行的、
  含 `<!-- … -->` 行的）。结论：「能编辑一条评论」证明不了这条评论是自己的；认自己的评论要靠 GitHub 的回答，再加上只有本 action
  会写的一行。

**2026-11-27（凌晨；UTC 仍是 2026-11-26 的 16:53–17:11）**（同一个 fork，`workflow_run` 写法的本地形态，action 第一次在这种触发器下运行。
被测的是提交 `af4c357` 的副本：`action.yml` 和 `reviewer_recommender/` 的 12 个文件逐字节相同；signal 文件是它当时的样子，没有 `reopened`；
listener 是示例里的 `find` job（当时字段之间是制表符），加上示例里注释掉的那两步（checkout 和本地 action），设成试运行，
再加一步独立的写入检查。`pull_request_target` 示例的本地形态改了个名，放在同一个测试分支上。临时默认分支 `test/prr-wr-base`，
顶端 `64e4e82f`。`af4c357` 之后的改动不在这次会话的被测范围里，分两批。第一批（§12.5）：
- 请求 reviewer 的 POST 不再由 `gh` 盲目重试，应答不明时先读请求列表——试运行不经过那一步，那次会话也没有请求过任何人；
- 名额把这次运行请求成功的人也算进去（此前记录行最多能记到 `2·top-n − 1` 个人）；已提交 review 的人改为读完文件之后、
  第一次写之前读（此前在循环之前读）；
  文件最多读五遍，每一遍读完都变了就以 1 退出（此前读三遍、退出 0）；评论的下一页没有游标时报错；
  评论发不出去而已经请求过人时，日志里写下请求了谁。这些都在读写之间，试运行和写入检查都没有经过；
- 查找步骤改用 `U+001F` 分隔字段（此前是制表符，空字段会被 `read` 吞掉）；signal 和 `pull_request_target` 示例加了 `reopened`，
  后者加了 `timeout-minutes: 15`。那次会话里没有关闭后重开的 PR，fork 里也没有 head 仓库已经不存在的 PR。
第二批（§12.6；这一节写到这里时，还没有哪一次会话在 GitHub 上跑过它）：没确认的请求占名额，下一次运行核实；已提交 review 的人
在最后一次读 PR 之前读；读到的文件是空的、没有人可推荐时也把 PR 再读一遍；运行在写评论之前失败时，日志也点名没确认的请求；
只评论模式也核实没确认的请求；最新的那条评论不在了就试更早的一条；查找把运行创建之后才打开的 PR 排除在候选之外。
这次会话之后 `action.yml` 没有改）：

- **listener 不在默认分支上时**：draft PR #20 的 signal 45862935475 之后没有 listener 运行（与 11-26 傍晚一样）。
- **action 在 `workflow_run` 下跑通了**（本地形态，14 次 listener 运行里的 8 次）。`workflow_run` 下 `github.event.pull_request` 为空，
  action 里交给 checkout 的 `ref` 也就是空的：检出的是默认分支顶端 `64e4e82f`，不是 PR 的 head。`PR_NUMBER` 是查找给出的号，与 `find`
  的输出每次都相同；`BASE_REF` 是默认分支名 `test/prr-wr-base`，不是 PR 的目标分支；`DRY_RUN` 为 true。5 次给出了推荐（只打印），
  3 次是 draft，不推荐。
- **查找的四种答案都出现过**，答 `none`、`several`、`closed` 的 6 次 `recommend` 都被跳过，什么都没写：
  - `number`，8 次，都是第一次查就找到（`find` job 3–5 秒）。其中一次（45864807730）另一个打开着的 PR（#21）有相同的 head 提交、
    在另一条分支上：只认运行所在分支上的那个（#26）。
  - `none`，2 次，都查满了三次（25–26 秒）。PR #21 连着 push 两次，为前一个 head 触发的 45863806019：搜索列出 1 条，head 已经
    不是这次运行的。另一次见下面。
  - `several`，3 次，都是第一次查就定下来。PR #22 和 #25 开在同一条分支上，目标分支不同：45864589847、45864598885 答 `#22, #25`。
    PR #28 在运行创建之后被关闭，与 #22 同 head：45865076356 答 `#22, #28`。
  - `closed`，1 次。PR #27 在运行创建之后被关闭：45864983388。
- **搜索会列出 head 已经前进的 PR**：#22、#25 的分支被 push 之前的那次运行（45864573261，head 是 push 之前的提交），搜索按那个提交
  仍列出这两个 PR，两条的 head 都已不是它，查找答 `none`（列出 2 条）。只按「搜到几条」判断是不够的，要逐条比对 head 提交。
- **共用 head 的 PR 不再打开着之后恢复推荐**：#25、#28 关掉，#22 所在的分支再 push 一次，新 head 只属于它，45865160031 认出 #22。
- **一打开就转 ready 的 PR 会启动两次 listener**：#21 打开 14 秒后转 ready，`opened` 和 `ready_for_review` 的 signal 各带来一次运行
  （45863515267、45863550373）。两个 `recommend` job 一前一后（16:58:08Z–16:58:33Z、16:58:35Z–16:58:55Z），没有重叠，开跑时 PR
  已转 ready 22 秒和 49 秒，所以两次看到的都是 ready，都算出了推荐。11-26 傍晚见到的是后到的顶掉了还没开跑的先来的；这次没有。
  带着真实写入时，第二次会读到第一次留下的记录行，不重复请求（§12.4 第 6 条，集成测试覆盖）；这次是试运行。
- **打到非默认分支的 PR**：draft PR #22 打到 `test/prr-wr-rel`（有 signal 文件，没有 listener）。默认分支上的 listener 45864019947
  找到它，draft 不推荐；转 ready 之后 45864177902 给出推荐，日志里写明读的是 `test/prr-wr-base`、PR 的目标是 `test/prr-wr-rel`。
- **`pull_request_target` 示例的本地形态**：3 次成功运行（45863524288、45864154591、45864340489）检出的是 PR 的 base 提交，带 `ref`；
  `BASE_REF` 是 PR 的目标分支；号取自事件，那一步没有给 `pull-request-number`。有合并冲突的 PR #24 没有 signal，它照常成功。
- **写入检查**（8 次，每次 12 项全过）。用的是 action 里认自己的评论、发评论的那两个函数，token 是 `recommend` job 的；评论都不点名任何人。
  两条诱饵（`github-actions[bot]` 写的，以本 action 的标题和一个旧版本的标题开头，没有记录行）不算自己的，日志里写明留着不动；
  发一条新的，再就地改成另一段文字；两条诱饵没有被改动；最后删除。
- **收尾**：默认分支 17:10:40Z 恢复为 `develop`（切出去不到 15 分钟）；测试分支全部删除；9 个测试 PR 已关闭，上面没有评论，
  也没有 review 请求；打开的 PR 0 个。
- **自动核对**：核对脚本对着保存下来的日志查了 267 项，全部通过；另有一个独立的脚本逐个日志交叉核对，结果一致。第一遍是 236/264，
  28 处不通过都是核对脚本的问题，不是运行的问题：27 处是脚本从步骤分组之后读环境变量，而真实日志把它们印在分组里面；
  1 处是脚本假设上面那两次运行一次看到 draft、一次看到 ready。改正脚本、给它补上自测（干净的日志通过，注入的每种错误都被抓住）之后重跑。

**2026-11-27（白天）**——三件只读的测量，都是在笔记本电脑上做的，不是在 GitHub 上运行。查找脚本已改用 REST 按 head 列出 PR
（§12.2、§12.7），第一件测的就是它。

- **脚本在上游真实运行上的结果**，样本比 11-26 那几次大。脚本从 `workflow-example-workflow-run.yml` 里逐字取出（99 行，之后只给一段
  注释加了日期），对两个仓库 `pull_request` 事件的运行执行，传入的是运行号和 head 提交。样本是每个 head 提交取一个的最新运行，
  各取到 40 个为止（iotdb 只有 27 个不同的 head 提交），加上各自 6 个「已关闭、head 提交带 `pull_request` 运行」的 PR 的运行；
  5 个运行两组里都有，去重后共 74 个（tsfile 44 个、iotdb 30 个）。33 个给出 PR 号（tsfile 18 个、iotdb 15 个），逐个从 PR 一侧
  核对，全部一致：head 提交、分支、head 仓库与这次运行的记录相同，PR 打开着，打开时间不晚于这次运行的创建时间；其中 31 个来自
  其他仓库，2 个是同仓分支上的。其余 41 个不给 PR 号，原因逐个查过：29 个的 PR 此后又有 push（列表给出的是 PR 现在的 head，
  已经不是这次运行的，脚本答 `none`）；12 个的 PR 在这次运行创建之后被关闭或合并（脚本答 `closed`）。答「没有」的每一个都与
  GitHub「最新 100 个 PR、不按 head 过滤」的列表比对过，没有一个对不上。脚本每次都以 0 退出。没有 `several` 的真实样本。
  这说明的是脚本在真实数据上的行为，不是 workflow 在 GitHub 上的运行。
- **提交端点与搜索的覆盖，重测**（§12.2 记的 11-26 那次只在 iotdb 上测了打开的 PR 和已关闭的 fork PR）。两个仓库各取最新的
  打开 PR 和已关闭 PR，共 112 个：来自 fork、打开着的 40 个，来自 fork、已关闭的 24 个，同仓分支、打开着的 36 个，同仓分支、
  已关闭的 12 个。搜索 112 个全部列出；`commits/<sha>/pulls` 依次是 0、22、36、10 个——对打开着的 fork PR 一个也不返回，
  对已关闭的偶尔漏（两种各漏 2 个）。搜索这次一个没漏，前一天在 iotdb 上漏过 1 个：漏不漏，事先没法知道。
- **REST 按 head 列表的覆盖与耗时**：两个仓库最新的 60 个 PR（任何状态）都是 60/60，head 分支已经删掉的照样列出。每次列出一两条，
  多数 1.3–1.6 秒，至多 2.5 秒。走的是 REST 的限额，超限怎么表现没有试过（§11）。
- **timeline 上的 review 请求事件带请求者**：`review_requested` 事件除了 `requested_reviewer`，还有 `review_requester` 和 `actor`
  （tsfile 15 个已关闭 PR 上的 13 个事件、iotdb 12 个已关闭 PR 上的 1 个事件，字段相同；样本里被请求的都是机器人账号）。
  所以「是谁请求的」从 timeline 上分辨得出，§12.6 第 2 条说它只能分辨「请求落地之后又被撤掉」这一种，说少了。
  这一次没有改用它来对账：要多读一个接口，而它对 fork PR、事件很多的 PR 是否完整，没有测过（§12.7）。

另外，**查找 job 的权限**（探针运行 45841886368，2026-11-26T14:43Z，`pull_request` 触发的一次性 workflow）：job 的权限是
`actions: read` 和 `pull-requests: read`，与 listener 的 `find` job 相同，没有 `contents: read`，也不 checkout。按运行号读运行对象、
按 head 提交搜索 PR 都成功。

**在真实 GitHub 上跑过的**：远程形态在 `pull_request_target` 上，`opened` / `ready_for_review` / `edited`
三种事件类型（包括已关闭的 PR），以及打到非默认分支的 PR 和有合并冲突的 PR；按提交 SHA 引用 action；
本地 action 形态在 `pull_request`（同仓 PR）和 `pull_request_target` 上（11-25）；评论的新建（11-25，中文文案）、
就地编辑、替换旧版本的评论；请求被拒的路径；只评论模式；试运行模式；base 提交落后于默认分支时检出与身份扫描的区分性场景；
`workflow_run` 写法的整条链路，本地形态、试运行（2026-11-27，见上）：signal、listener、查找的四种答案、action 检出默认分支并得到
PR 的号；`pull_request_target` 下本地形态检出 PR 的 base 提交；action 里认评论、发评论的函数在 workflow 的 token 下新建一条英文评论、
就地编辑，不把没有记录行的同标题评论当成自己的（写入检查）。

**没在真实 GitHub 上跑过的**：**远程形态**在 `workflow_run` 下的运行（本地形态跑过；两者的 `action.yml` 相同，差的只是 action 的文件
从哪里来）；action 在 `workflow_run` 下带着真实写入的一次完整运行（试运行和写入检查是分开跑的）；跨仓库 PR（fork → 上游）在
`workflow_run` 下的整条链路（构造不出来，见上）；请求 reviewer **成功**的路径（fork 没有协作者）；
跨仓库 fork PR + `pull_request` 的只读 403 路径（单个账号构造不出来）；action 的一次完整运行用英文文案**新建**评论
（发评论的函数本身在写入检查里新建过）；`reopened` 事件；字段之间换成 `U+001F` 之后、以及按打开时间排除候选之后的查找步骤在 workflow 里的运行；
改打到另一个分支之后重跑 `pull_request_target` 的 job（重跑沿用原事件是 GitHub 的行为，读自它的文档，没有试过）；
2026-11-27 那次会话之后对 action 的改动（见该节）。action 的这些路径由「真实 `gh` + 假 API」的集成测试覆盖；
查找步骤由「`bash -e` + 替身 `gh` + 真 jq」的测试覆盖，并手工在真实数据上跑过（见上）；触发器本身只有对 workflow 文件的静态比对。

## 10. v2 / v2.1 的内容（2026-11-05）

### 10.1 Maven 依赖图接缝加成（deps.py）

见 §3「接缝加分」。

### 10.2 Review 负载均衡（reviewlog.fetch_pending_reviews）

实时统计打开的 PR 上的 `requested_reviewers`（REST `/pulls?state=open`，最多读 10 页、1000 个打开的 PR）：每个挂起请求
对总分乘 0.75，达到 6 个直接排除。**当前 PR 自己的 review 请求不计入**：`synchronize` 之后的重算里，上一轮请求的 reviewer
已经挂在请求列表上，计入的话他们会在这一轮降权，空出来的名次让给别人的下一次请求——每 push 一次就多请求一批人。
**只在 action 实时运行时生效**——回测的参考时间在过去，「当时的待审数」拿不到。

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
- **没在真实 GitHub 上跑过的路径**（§9 末尾）：远程形态在 `workflow_run` 下的运行（本地形态跑过）；action 在 `workflow_run` 下
  带着真实写入的一次完整运行（试运行和写入检查是分开跑的）；跨仓库 PR 在 `workflow_run` 下的整条链路（GitHub 不允许从父仓库的
  分支向 fork 开 PR，构造不出来，只有只读验证）；`reopened` 事件，以及 2026-11-27 凌晨那次会话之后对 action 的改动
  （§12.5、§12.6：没确认的请求占名额、按打开时间排除候选、只评论模式核实没确认的请求）；另有三条只有集成测试覆盖：
  请求 reviewer 成功、fork PR 在 `pull_request` 下的只读 token、完整运行新建英文评论。
- **两种写法都不带 `edited`**：这个事件对标题、描述的每一次改动都会触发，推荐却不因此改变。PR 被改打到另一个分支之后，
  推荐要等下一次提交（`synchronize`）或者重跑 job；不带 `synchronize` 的示例里只有后者。重跑 job 沿用的是原事件：
  `pull_request_target` 下 checkout 钉的是事件里的 base 提交，也就是 PR 原来的目标分支——文件读的是 PR 现在的（对新 base 的 diff），
  模块和历史却是原分支的。这样的运行不请求 reviewer（2026-11-27 起，§12.7）：按原分支选出来的人，不是对着新 base 会选的那些，
  而请求发出去收不回。评论照发，点名，并说这次没有请求、读的是哪个分支（§4）。signal 写法下，或者示例加了 `synchronize`，
  下一次提交带来的运行带着新的 base，照常请求。重跑沿用原来的提交和 ref 是 GitHub 的文档写的；事件负载里的 PR base 也随之沿用，
  是推断，没有在 GitHub 上试过。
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
- **可能由两个 PR 启动的运行不推荐**（§12.2、§12.4）：同一个仓库的同一条分支开到两个 base 分支，两个 PR 都打开着——
  `workflow_run` 写法不知道是哪个触发的，两个都不写，直到其中一个被 push。iotdb 打开的 PR 里没有这种情形（2026-11-26）。
  能这么做的只有 PR 的作者（或能往那个 fork 推送的人）：head 仓库不同就不算候选，拿别人的提交在自己的仓库里另开一个 PR 影响不到人家。
  查找比较 PR 的打开时间与这次运行的创建时间（§12.6；2026-11-27 起）：在运行创建之后才打开的 PR 不算候选——它那时还不存在，
  启动不了这次运行。所以其中一个是运行创建之后才打开的（不论之后关没关），认出的是另一个；此前这样的两个都算候选，
  答的是 `several` 或 `closed`，什么都不推荐。在运行创建之前打开、之后又关掉的，仍是候选（答 `closed`）。
  两处残余。其一，同一秒内打开的不排除，因为触发这次运行的 PR 与运行创建可以落在同一秒，没法区分；它要被当成启动运行的那个，
  还得列表恰好漏掉真正的那个。其二，两个时间取自两个接口（PR 的列表、运行对象），都精确到秒，两者若有偏差，规则也差同样的量：
  启动运行的那个 PR 可能被排除（少一次推荐），运行刚创建之后打开的也可能被算成候选（与没有这条规则时一样）。
  集成测试覆盖了 `several`、`closed` 两种答案和按打开时间排除的规则。
- **每个 reviewer 每个 PR 只请求一次，依据是评论末尾的记录行**（§12.4）：评论被人删掉，记录就没了，那个人可能被再请求一次。
  被 GitHub 拒绝的人不进记录，评论里写的是「没能请求」。请求的应答不明时先读 PR 的请求列表，人在列表上就不重发，最后一次失败
  之后也读（§12.5）；重试被明确拒绝、而此前有一次应答不明时也先读（§12.7）——被拒的那一次没有落地，应答不明的那一次可能落了。
  列表读不到就不写评论、运行失败（§4 的退出码）。读完列表人不在上面、而请求其实在读完列表之后才落地的，
  算「没确认」，占一个名额（下一条）。评论写成了的前提下，会再请求一次的只有「请求事后被人撤掉、又没有提交 review」，
  以及下一条说的落地极晚的那一种。
- **没确认落地的请求占名额**（2026-11-27 起，§12.6）：连试三次都是应答不明或「稍后再试」，并且每次读的请求列表上都没有这个人，
  就算没确认。重试被明确拒绝、而此前有一次应答不明的，按那一次算（§12.7）：被拒的那一次没有落地，应答不明的那一次可能落了。
  评论里不写「已请求」，也不写「没能请求」，而是写不知道请求到没到 GitHub，并请人手动加（§4）；记录行里另记一节，
  占一个 `top-n` 名额——GitHub 可能已经请求了、只是应答丢了，再请求一个人就超出了 `top-n`。下一次运行核实：人在请求列表上，
  或者已提交 review，就改记为请求过，从此算进 `top-n`；两处都没有，名额放出来，他按普通候选对待（还在前 `top-n` 就再请求一次），
  日志里写明。请求列表看两份——读文件之前那次读 PR 的和最后一次读 PR 的，哪一份上有都算（§12.7）。只评论模式和试运行也核实，
  否则上一条评论里的提醒会在更新时丢掉；读到文件、有候选的运行才走到这一步，什么都没读到的运行在它之前就结束了。
  照着评论的提示手动加进 Reviewers 框的人，同样算请求过：action 只看人在不在请求列表上，分不清是谁请求的（§12.7）。
  代价与残余：
  - 请求其实没到 GitHub 时，名额要到下一次运行才放出来。示例的 `pull_request_target` 不带 `synchronize`，可能没有下一次运行，
    那就少请求一个人——所以评论里请人手动加。
  - 请求落地了、但下一次运行读列表时 GitHub 还没显示：名额被放出来，可能多请求一个人。占名额的规则把它压到了「落地极晚」
    这一格，没有消除。
  - 运行在写评论之前就失败（请求列表读不到，或者评论没发出去）：这次运行里没确认的请求不在任何记录里，只在日志里点名；
    下一次运行靠请求列表认出他们（照实写「已在请求列表里」），不算进名额。
- **对账看的是请求列表和已提交的 review**（§12.5、§12.7）：请求的应答丢了之后、读列表之前就提交 review 的人，已经不在列表上，
  这一次运行里算没确认、占一个名额，评论请人手动加——其实他已经 review 了，这句提醒是多余的。从发出请求到读完列表只有几秒，
  这种情形要在那几秒里提交 review 才会出现。下一次运行读到他的 review，改记为请求过，不会再请求。
  请求列表看两份（上一条）是为另一种情形：没确认的请求其实落了地，人又赶在这次运行读完 review 列表之后、最后一次读 PR 之前
  提交了 review。最后一次读到的请求列表上已经没有他（GitHub 在人提交 review 时把他从列表上拿掉），review 列表里也没有他
  （那是在他提交之前读的）；读文件之前那次读到的请求列表上有他。
- **评论没写成的那次运行不留记录**（§12.4、§12.5）：请求 reviewer 在写评论之前。评论没写成——创建被拒、应答不明而对不了账、
  或者因为不知道某个请求落没落地而不写——在那之前已经成功的请求就不在任何记录里。下一次运行靠请求列表认出这些人
  （照实写「已在请求列表里」），不把他们算进名额，所以一个 PR 上被本 action 请求的总数可以超过 `top-n`：每有一次这样的运行，
  最多多出那次请求成功的人数。请求事后被人撤掉、又没有提交 review 的，会被再请求一次。
  评论发不出去而这次已经请求过人时，日志里写下请求了谁；这次有没确认的请求，也一并写下（§12.6）。
  日志里还说记录在不在：每一次尝试都被 GitHub 拒绝，记录肯定不在；评论的应答不明——重试被拒、而此前有一次应答不明的
  也算（§12.7）——就不知道在不在。
- **有人被拒绝时不顺延**（§12.5）：一次运行里，请求被 GitHub 拒绝的人不由排名靠后的人顶替，评论里写明是谁、为什么。
  表格在请求之前就写定了，换上来的人不在表里。这个人不进记录行，之后的运行按当时的排名重新推荐：
  他还排在前 `top-n`，就再请求一次（多半还是被拒，评论里照实写）；别人排进了前 `top-n` 而名额没用完，就请求别人。
- **`COMMENTED` 状态的 review 也算「已 review」**（§12.5）：作者以外的人提交过任何一种 review，本 action 就不再请求他。
  请求过之后提交的 review——评论式的也在内——都会让他离开请求列表，再请求一次是多余的通知。
  只把 `APPROVED` 和 `CHANGES_REQUESTED` 算数，是可以改的取舍。
- **REST 的限额够不够没有实测**（§12.2、§12.7）：查找列出 head 是这次运行所在分支的 PR（`GET /repos/<owner>/<repo>/pulls`，
  带 `head=` 和 `state=all`，逐页读完），走的是 REST 的限额，不再是搜索的；超限回什么、`gh --paginate` 遇到限额怎么表现，没有试过。
  列表失败时查找这一步失败，不当作「没有这个 PR」——超限的后果是没有推荐、运行是红的，不是推荐到别的 PR 上。
- **写之前最后读一次 PR、读一次 review，与写入之间的一瞬间**（§12.4、§12.6）：这期间发生的 push 抓不住，推荐对着的是刚刚被替换掉的文件；
  signal 写法下，由新 head 触发的那次运行随后会更新评论；不带 `synchronize` 的 `pull_request_target` 示例下没有这样的运行。
- **目标分支的顶端动了会重读**（2026-11-27 起，§12.7）：每读一遍 PR，读一次它目标分支的顶端，只对打开着的 PR 读；顶端动了，
  文件按新的重读——叠在另一个 PR 上的 PR，下面那个在这期间合并了，diff 就换了一份；五遍都变同样以 1 退出。目标分支已经不在了
  （404），或者读回来的不是 40 位十六进制，运行失败（1），在读任何文件之前。残余：最后一次读 PR 之后到写完之间顶端动了的抓不住，
  base 分支前进也不触发示例里的任何一种事件。GitHub 列出的文件对着的是它算出来的合并提交，base 分支前进之后重算它要一点时间，
  重读的那一遍未必已经是新的 diff——这一条是推断，没有测过。每次运行因此多一到五次 REST 请求。
  先读 review、后读 PR，所以读 review 的那段时间里 PR 关闭、变回 draft、换了 head 都能抓到；抓不住的是读完 PR 之后到写完的这段时间。
  这期间提交了 review 的人，轮到请求他时还是会被请求：从读完 review 到请求完只有几秒。
- **负载信号最多读 1000 个打开的 PR**（§10.2）：打开的 PR 多于这个数的仓库，只按列表最前面的 1000 个算，日志里不说明。
  iotdb 2026-11-27 有 326 个打开的 PR，tsfile 有 71 个。
- **列表晚一步时没有推荐**：列表只问一次（§12.2）；落空的话这次运行以提示结束，没有推荐，要等之后的一个事件。
  列表晚没晚过，没有见到：2026-11-26 在四个繁忙的公开仓库里只读监视了 7 个新开的 PR，打开后 7–32 秒时在「最新 100 个打开的 PR」
  的列表里和搜索里都找得到；按 head 过滤的列表没有这样监视过。
- **列表不全时仍可能写错 PR**（§12.7）：这样的 PR 有两个时，哪一个是启动运行的那个，从列表上看不出来，所以两个都不写（`several`）。
  要写错，得列表漏掉了、或者还没列出启动运行的那个，又列出了另一个——而两个 PR 要共用 head，只有 PR 的作者，或者能往那个 fork
  推送的人做得到。搜索会漏（§12.2），所以改用了列表；列表在两个仓库最新的 60 个 PR 上没有漏过，晚一步也没有见到（§9），
  但都不是保证。
- **ASF 仓库里，允许名单之外的 action 默认被拦**（§12.2）：`apache/*`、`github/*`、`actions/*` 以外的 action 要先过安全审查、
  进 `apache/infrastructure-actions` 的允许名单才能运行。名单按提交记：action 每出一个新版本，都要再过一次审查才用得上。
  在那之前，ASF 仓库能用的是把 action 的文件放进仓库、以本地路径调用
  的写法（vendored）。
- **来自 fork 的 PR 要等 signal 被批准**：按 ASF 政策，「非提交者的运行是否要批准」这个选项的默认值是「外部贡献者一律要批准」
  （仓库可以申请改成只第一次要批准）。批准之前 signal 不跑，`workflow_run` 也就不触发。iotdb 当前用的是哪一种，公开数据看不出来：
  2026-11-26 最近打开的 46 个 fork PR 里，29 个立刻有运行记录，8 个等了 10 分钟到 14 小时，9 个没有（原因都没有记录）。
- **推荐是启发式的**：它按提交和 review 的历史排序，不了解角色分工，也不读 PR 的内容（标题、描述、改动本身都不看）。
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

测试：150 个（五个文件）。其中一组用真实的 `gh` CLI 对着进程内的假 GitHub 跑完整的 action 流程，
覆盖请求 reviewer 的成功、已被请求、失败三种结果，评论的新建、就地更新、去重（编辑最新的一条、只删同一作者的旧评论、
编辑被拒时改为新建）、POST 的应答丢失后不重发，`PR_NUMBER` 不合法（空、带前导零、非 ASCII 数字等）时的报错，
PR 已关闭时不动它、拿不准它是否还开着时退出 1，以及「读的分支不是 PR 的目标分支」时评论里的说明行；
另一个测试守着 `action.yml` 里与权限有关的几项（只检出 base 一侧或默认分支的提交、不保留凭据、checkout 固定到提交 SHA、
每个输入都接到了环境变量上、`BASE_REF` 的表达式）；还有一组守着三个 workflow 文件（§12.2）：短的块逐行整块比较——
权限、表达式、步骤都加不进去——并用替身 `gh` 在 `bash -e` 下真的执行查找 PR 的那段脚本，替身记下每次调用的完整参数。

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

- **signal workflow**（`reviewer-signal.yml`）：`pull_request` 触发，types 为 `opened`、`ready_for_review`、`synchronize`、`reopened`；
  `permissions: {}`，不检出任何东西，只跑一个 echo，跑完即止。它的定义取自触发它的 PR（合并引用），所以 PR 作者可以改它——
  它什么都不持有，改了也拿不到什么。**它要放在每一个接收 PR 的分支上**：`pull_request` 的定义取自合并引用（base 分支 + PR），
  文件只在默认分支上时，打到别的分支的 PR 没有 signal（§9）。
- **特权 workflow**（`reviewer-recommend.yml`）：`workflow_run` 触发，**只放在默认分支上**（GitHub 只从默认分支运行它；
  文件不在默认分支上时事件不触发）。顶层 `permissions: {}`，两个 job：
  - `find`（`actions: read` + `pull-requests: read`，`timeout-minutes: 5`）：`if:` 只有两条——由 `pull_request` 启动、且
    `conclusion` 为 `success` 的 signal 运行；只有一个 step，把运行号和 `head_sha` 经 `env:` 送进 shell，先校验（一个是不带
    前导零的数字，一个是 40 位十六进制），再用只读 token 按运行号读这次运行是什么、列出 head 是这次运行所在分支的 PR，把 PR 号写进 `$GITHUB_OUTPUT`。
    这个 job 不检出任何东西，不用任何 action。
  - `recommend`（`needs: find`，`if: needs.find.outputs.number != ''`，`contents: read` + `pull-requests: write`，
    `timeout-minutes: 15`）：只有一个 step，调用远程 action。按 PR 号设并发组，`cancel-in-progress: false`。
- **事件里只取四个字段**：`event`、`conclusion` 用来决定跑不跑（在 `if:` 里）；运行的 `id` 和 `head_sha` 是两个标识，
  由 GitHub 设置，PR 伪造不了——前者经 `env:` 送进 shell 用来向 API 问这次运行是什么，后者用来与 API 的回答核对。
  没有任何事件值被插进 `run:` 脚本。运行的分支、head 所在的仓库、创建时间都不取自事件，而是按 `id` 读回来的。
  `workflow_run` 事件里没有可以直接用的 PR：`github.event.pull_request` 为 null；
  对 fork PR，`workflow_run.pull_requests` 数组也是空的（政策原话；同仓 PR 的事件里它有条目，§9），所以 PR 通过 API 列出来。
  同仓 PR 的那份条目没有被用作第二个来源：fork PR 没有它，而且两个共用 head 的同仓 PR 是否都会列出没有测过——
  查找对两种 PR 走同一条路。

**为什么拆成两个 job**：并发组要按 PR 号来设，而 PR 号要到 `find` 里查出来才知道；带写权限的 job 又必须排在 `find` 之后。
不拆就没有并发组，「draft 一打开就转 ready」的两次运行会重叠，各自都没看到对方的评论、各发一条。并发组设在 job 级
（组名引用 `needs.find.outputs.number`）。fork 上实测（§9）：同一 PR 的两次运行相隔 15 秒到达，先到的那次 `recommend`
已排队、尚未开跑，后到的到达时它被替换为 cancelled，后到的跑完。按机制推断，被顶掉的运行总会被同一个 head 或更新的 head
的运行取代：旧 head 的运行在 `find` 那一步就找不到 PR（PR 的 head 已经前进了），进不了并发组。

**查找 PR 的脚本**（相对政策示例的改动）：

- **去掉 `| head -n1` 管道**，由 jq 取结果，答案带着标签。`run:` 不写 `shell:` 时 GitHub 用的是 `bash -e`，没有 pipefail：
  `gh … | head -n1` 在查询失败时这一步照样成功、PR 号为空，与「作者又 push 了」无法区分，推荐就这样静默跳过。
  把政策原文的那三行换进示例文件跑测试可以复现：这一步以退出码 0 结束，PR 号为空。现在的答案有四种——
  `number:<号>`、`several:<号,号>`、`closed:<号>`、`none:<列表给出的条数>`（含义见下一条）。
  脚本按标签分派：`number:` 取出 PR 号；其余三种打印一句说明后以 0 退出，PR 号留空，`recommend` 跳过；
  **其余任何输出都让这一步失败**。读不出这次运行、读回的 head 提交与事件里的不同、列表的某一行不是预期的形状，也都让这一步失败。
  列表失败本来就会让这一步失败（`gh --paginate` 任一页失败都以非零退出；`set -e` 下赋值语句的
  退出码就是命令替换里那条命令的退出码），空输出算失败是防着这一层被绕过（比如有人加一句 `|| true`）。
- **先按运行号读这次运行，再找 PR**（2026-11-26 第三轮审查之后加的，§12.4）。只按 head 提交搜到「恰好一个」，不等于它就是触发的那一个：
  两个 PR 共用 head、触发的那个在 `find` 之前被关掉时，只剩另一个打开着，评论会落到它头上。所以查找多做两件事。
  一是按运行号读运行对象，取它在哪个分支上、head 在哪个仓库、何时创建；读回的 head 提交必须等于事件里的。
  二是把已关闭的 PR 也列进来（`state=all`），拿 PR 的关闭时间与运行的创建时间相比。
  **候选**是「head 提交是这次运行的、分支是这次运行所在的、head 仓库是这次运行 head 所在的仓库」的 PR：同一个提交在另一条分支上、
  或在另一个仓库里，是另一个 PR 的。在这次运行创建之后才打开的 PR 不是候选（2026-11-27 起，§12.6）：它那时还不存在，启动不了这次运行；
  所以列表也取每个 PR 的打开时间，打开时间不是预期的形状同样让这一步失败。
  候选里，打开着的和「运行创建之后才关闭」的都可能是触发的那一个，运行开始之前就关闭的不可能是。
  恰好一个打开的候选、没有关闭的候选：就是它（`number:`）。候选多于一个：分不清是哪个，都不写（`several:`）。
  没有打开的候选、恰好一个关闭的候选：就是它，但已经关了，什么都不写（`closed:`）。其余情况：没有（`none:`）。
  此前没有比较打开时间：一个在运行创建之后才打开的 PR 也算候选，连同这次运行真正属于的那个 PR，是两个候选，
  后果只是 `several` 或 `closed`，也就是少一次推荐。
- **列表按 head 过滤，逐页读完**（2026-11-27 起，§12.7）。查找不用搜索了，改用 REST 的 PR 列表：`head=<head 仓库的所有者>:<分支>`、
  `state=all`，`gh api --paginate` 读完每一页。fork PR 与同仓 PR 走同一条路。实测每次列出一两条（§9），任一页读不了这一步就失败。
  列表的条数写进 `none:` 的答案里，日志里能看到当时列出了多少个。iotdb 打开的 PR 里没有共用 head 的（2026-11-26）。
- **只问一次**（2026-11-27 起；此前空结果时隔 10 秒再查，最多三次）。重试是给搜索索引准备的；列表不靠索引，而空结果又是
  「作者又 push 了」的正常情形——列表给出的是每个 PR 现在的 head，push 过的 PR 不在其中。2026-11-26 在四个繁忙的
  公开仓库（NixOS/nixpkgs、microsoft/vscode、home-assistant/core、apache/arrow）上只读监视了 12 分钟里的 7 个新开 PR：
  第一次检查（PR 打开后 7–32 秒）时搜索全部找得到，「最新 100 个打开的 PR」的列表里也都在，没有测到延迟。按 head 过滤的
  列表有没有延迟，没有监视过（§11）。改之前 fork 上的五次查找都是在第一次就找到（`find` 4 秒）；
  旧 head 的那一次查满三次、共 22 秒后放弃。

查找原先用 GitHub 的搜索（`gh pr list --search <sha>`，政策示例的写法），2026-11-27 改为 REST 按 head 列出（§12.7）。
三个办法都试过：

- **「按提交列出关联 PR」接口**（`GET /commits/<sha>/pulls`）：不行。2026-11-26 在 apache/iotdb 上实测，打开的 PR 里，
  同仓分支的 20/20 返回，**来自 fork 的 0/20 返回**（都是空数组）；已关闭的 fork PR 另测 12 个，该接口返回 9 个
  （没返回的 3 个都未合并），搜索返回 11 个。2026-11-27 在两个仓库上重测 112 个 PR（§9）：打开着的 fork PR，
  两个仓库都是 0/20。
- **搜索**：会漏，漏不漏事先没法知道。2026-11-26 已关闭的 fork PR 12 个里漏 1 个；2026-11-27 重测，112 个一个没漏。
  共用 head 的另一个 PR 若被漏掉，查找就可能把它当成启动运行的那个（§12.7 第 1 条）。索引还可能晚一步（见上）。
- **REST 按 head 列表**：不是索引。两个仓库最新的 60 个 PR（任何状态）都是 60/60，head 分支已经删掉的照样列出，
  多数 1.3–1.6 秒，至多 2.5 秒（2026-11-27，§9）。走的是 REST 的限额，超限怎么表现没有试过（§11）。

形态定为**远程 action**，钉到完整提交 SHA（ASF 要求外部 action 钉到项目评审过的提交）。README 和示例里以远程形态为准；
`workflow-example.yml` 里的本地形态（vendored）作为注释保留，其中 `actions/checkout` 同样钉到提交 SHA——那一步运行在
持有写 token 的 job 里。

**远程 action 在 ASF 仓库里跑不起来，直到进了允许名单。** ASF 的 `apache/infrastructure-actions` 仓库维护这份名单
（`actions.yml`）：`apache/*` 仓库默认拦下来自外部的 action，只有 `apache/*`、`github/*`、`actions/*` 三个命名空间是自动允许的，
其余的要先过安全审查、由 Infra 加进名单；另一条路是把 action 捐给 `apache/infrastructure-actions`。在那之前能用的只有本地形态。
所以 `workflow-example-workflow-run.yml` 的 `recommend` job 里，远程那一步之后以注释给出了等价的本地写法，README 也有完整的一份：
先 `actions/checkout`（钉到与 `action.yml` 相同的提交，`fetch-depth: 0`，`persist-credentials: false`，**不写 `ref:`**——
这个 workflow 从默认分支运行，检出的就是这次运行的提交，而不是 job 开跑时分支的顶端；写了就得自己保证它指向那个提交，
而且即使写对了，也会被 checkout 自己的守卫拒绝，见下面关于 `ref` 的一条），
再 `uses: ./.github/actions/reviewer-recommender`，输入与远程那一步逐项相同。这个形态下，带写 token 的 job 里跑的是
checkout 和仓库自己的 action，没有任何外部代码（`actions/checkout` 除外）。

两种形态各有代价：远程形态更新 action 只需改 workflow 里的一行提交号，但要先过允许名单；本地形态随时可用，但每次更新都要
把 action 的文件重新拷进仓库（`action.yml`、`reviewer_recommender/`、`LICENSE`），并且和调用它的 workflow 一起改——
workflow 传了这版 action 没声明的输入时，GitHub 在启动那一步时就会报错。

action 一侧的改动：

- 新增可选输入 `pull-request-number`：`workflow_run` 事件里没有 PR，只能由 workflow 传入；不传时仍取事件里的 PR 号
  （`inputs.pull-request-number || github.event.pull_request.number`）。这个表达式按 GitHub 的规则只把空串当作「没传」，
  所以 `0`、`#12`、空格都会压过事件里的 PR 号；action 入口对这类值报错并退出（2），在问任何 API 之前。
  合法的值是 1 到 12 位 ASCII 数字、不带前导零（先去掉首尾空白）。原先用 `isdecimal()` 加上位数和「不全为零」两个判断，
  它会放行别的文字里的数字（`int('١٢')` 是 12）和带前导零的写法；现在用正则。
- 新增环境变量 `BASE_REF`（`github.event.pull_request.base.ref || github.ref_name`）：盘上检出的是哪个分支。它和 PR 的目标
  分支不同时，日志里说明，评论的表格上方多一行（§4）。`pull_request` / `pull_request_target` 下这样的运行还不请求 reviewer
  （2026-11-27 起，§12.7）：按原分支选出来的人，不是对着新 base 会选的那些，而请求发出去收不回。它只出现在改打到另一个分支
  之后的重跑里。`workflow_run` 下读默认分支是常态，照常请求。
- checkout 的 `ref` 只在 `pull_request_target` 下有值：`github.event.pull_request.base.sha`，PR 的 base 提交。
  `workflow_run` 下事件里没有 PR，`ref` 为空，checkout 走它自己的默认路径，检出的是事件自带的 `github.ref` + `github.sha`——
  这次运行所在的默认分支提交（一个提交，不是分支名），也是这种 workflow 唯一允许检出的分支。
  不用 `github.ref`（分支名）：`workflow_run` 的 job 可能排很久队才开跑，按分支名检出拿到的是开跑时的顶端，不是 listener
  文件所在的那个提交。
  曾经写成 `… || github.sha`，第三轮审查指出那样写会被拒（§12.4）：`actions/checkout` 在 `pull_request_target` 和 `workflow_run`
  两个事件下有一道守卫——被明确告知的提交若就是来自 fork 的 PR 的 head 提交，就拒绝检出。fork 的一份默认分支与上游同步、
  拿它去打一个落后的分支时，PR 的 head 提交正是默认分支的顶端，也就是 `github.sha`。不写 `ref`，checkout 不对事件自带的提交
  做这道检查。这一条是读 checkout 的源码（`unsafe-pr-checkout-helper.ts`、`input-helper.ts`）得出的，没有在 GitHub 上复现。
- **PR 是否还开着在读任何东西之前查**：`workflow_run` 的 job 可能排很久队，等到它时 PR 也许已经关闭或合并。`state` 为
  `closed` 就以 0 退出，什么都不写；既不是 `open` 也不是 `closed` 则报错退出（1）。head 提交读回来不是 40 位十六进制也报错退出（1）。
- draft 判断挪进 action（读 API 的 `draft` 字段，命中就退出、什么都不写）。signal workflow 里的 draft 标志来自 PR 自己，不可信。
- **负载里不计当前 PR 自己的 review 请求**（§10.2）。
- **写之前把 PR 再读一遍**（第三轮审查之后加的，§12.4）：读完文件、打完分之后、第一次写之前，再读一次 PR：已关闭、又变回 draft，
  什么都不写；head 提交变了，按新的 head 把文件重读一遍再打分；目标分支变了（被改打到另一个分支，diff 换了一份）也重读。
  最多读三次，前两次读完后都变了就什么都不写，由最后一次变化触发的运行去推荐。
  （2026-11-27 改为最多读五遍，每一遍读完都变了就以 1 退出；读到的文件是空的、没有人可推荐时也把 PR 再读一遍，§12.5、§12.6。
  同日又加了一条：目标分支的顶端动了也重读，§12.7。）
- 评论去重：发评论前列出本 action 的评论——GitHub 说 token 所属的账号写的（GraphQL 的 `viewerDidAuthor`）、标题是本 action 的标题、
  末尾有本 action 写的记录行，三条都满足才算（§12.4）。有就就地编辑最新的一条，编辑成功后删除本 action 的其余几条；
  编辑时被告知那条评论已经不在了（404）就试更早的一条，全都不在了才新建（§12.6）。别的评论（另一个账号写的、同一账号为别的 workflow 写的、没有记录行的旧版评论）
  一律不动：另发一条新的，日志里说明哪一条没动。删除失败只告警，不让一次成功的推荐因为清理失败而失败。
  这是并发组之外的又一层保险。
- **可能已经执行的写请求不盲目重发**。新建评论：POST 失败且错误是瞬时的一种（超时、5xx、429）时，先列出评论，发现自己的评论里有一条
  正文与这次要发的完全相同，就当作已经发了；没有才等 2、4 秒各重试一次。第三次也失败的话同样先对账再报错，列不出评论来对账就报错。
  新建评论、编辑评论、请求 reviewer 三条路径走的是同一个函数 `_write_once`（2026-11-27 起，§12.7）：每次失败之后，只要此前
  有一次尝试应答不明，就先读回来看它在不在——在，当作做成；不在才重发。读不回来，就按「不知道落没落地」处理。每一次尝试都被
  明确拒绝（403 等）的，不重试，直接报错退出（1）。重试被拒、而此前有一次应答不明的，不算「明确被拒」：被拒的那一次没有落地，
  应答不明的那一次可能落了，照样先对账。编辑评论：应答丢了也先对账——那条评论的正文已经是这次要写的，当作做成；
  没有才重发（此前由 `gh_api` 原样重发）；连续三次瞬时失败就报错退出（1），
  不改为新建——不知道那次编辑落没落地，再发一条可能变成两条，下一次运行会接着编辑原来那条。
  请求 reviewer 也一样（§12.5、§12.6）：失败是瞬时的一种，就先读 PR 的请求列表，人在列表上就当作请求成功了，不在才重发；
  第三次失败之后也读。列表读不到就不写评论、运行失败（1）。读到了、人不在，算没确认，占一个名额。
  重试被拒时也是这几步（上一条）：人在列表上，当作做成；不在，算没确认。评论的新建、编辑在同样的情形下也一样：对不上账，
  日志说的是不知道在不在记录上，而不是「不在任何记录上」。早先没确认的请求，在下一次运行里对账时看两份请求列表——读文件之前
  那次读 PR 的和最后一次读 PR 的——并且先看已提交的 review（§12.7）。

行为上的变化及其规模见 §11：有合并冲突的 PR 得不到推荐；signal 文件要在每一个接收 PR 的分支上；推荐取决于 signal 跑不跑；
打到非默认分支的 PR 按默认分支的历史和布局推荐。

部署相关的事实（2026-11-26 实测）：

- `pull_request_target` 在 ASF 仓库里技术上还没全停：当天 kafka、lucene、superset、camel、beam 等仓库仍有该事件的运行。
  iotdb 的 18 个 workflow 都不用它，最后一个（`greetings.yml`）在 2026-02-24 被删。
- iotdb 全量检出在 runner 上约 22–28 秒（取自它自己的 workflow），有 326 个打开的 PR（11-25 数到 321 个）。
- **外部贡献者的运行要不要批准**：政策写的默认值是「一律要批准」，仓库要改成「只第一次要批准」得开 Infra 的 Jira 工单，
  并附上邮件列表里 PMC 共识投票的链接。iotdb 当前是哪一种，仓库设置不公开，从外面看不出来（§11）。
- **远程 action 要先进允许名单**：名单的真源是 `apache/infrastructure-actions` 的 `actions.yml`，由它生成 `approved_patterns.yml`
  供整个 ASF 组织使用；加条目要向该仓库开 PR，过安全审查，并由其维护者批准。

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
95 处，每一处都有测试失败。被改动的三个测试文件（`test_workflows.py`、`test_core.py`、`test_gh_integration.py`，118 个）全绿是基线。

- 第一遍（67 处）有一处漏网：`workflow-example.yml` 里注释掉的 vendored 形态把 `actions/checkout` 换成不带提交号的写法，
  没有测试失败。它是要被人照抄进带写权限的 job 的，所以补了一个测试，守着它的提交号与 `action.yml` 用的是同一个，
  README 里那一段也一样。
- 第二遍（95 处，`workflow_run` 写法改完之后）有一处漏网：「拿不准 PR 是否还开着」被改成「当作已关闭」，没有测试失败，
  因为当时的用例只给了 `open`、`closed` 两种值。补上 state 为别的值和为空的两组用例后，这一组的 3 处变异都被抓住。

**Codex，第二轮**（远程形态的提交 `acff3c9`，改完上面两轮的发现之后）：常规审查的结论是 `needs-attention`，5 条；
对抗式审查的结论也是 `needs-attention`，10 条（高 4、中 5、低 1），其中 4 条与常规审查的重合，合计 11 个问题。
「处理」一栏都是已完成的。

| # | 发现 | 处理 |
|---|---|---|
| P1 / 高 | 按 head 提交搜到「恰好一个」不等于就是触发的那一个：两个 PR 共用 head、触发的那个在 `find` 之前关闭时，搜索只看打开的 PR，评论会落到另一个上；有上限的搜索也可能漏掉源头，得到与「作者又 push 了」一样的绿色跳过 | 查找结果分三种带标签的答案，多于一个时两个都不写；`--limit 1000`，列出的条数写进日志（§12.2）。GitHub 没有给出触发 PR 的关联（`github.event.pull_request` 为 null；`workflow_run.pull_requests` 对 fork PR 是空的），没有别的办法确认，所以是「存疑就不写」 |
| P2 / 高 | `/user` 读不到时，把任何 `[bot]` 账号、标题相同的评论当成自己的，去重时可能编辑或删掉别的机器人的评论 | 编辑成功才算证明是自己的；编辑被拒就改为新建，什么都不删；编辑成功后只删除与被编辑的那条同一作者的评论（§12.2）。假 API 按「只有作者能编辑评论」模拟，有测试 |
| P2 / 中 | `recommend` 排队期间作者又 push 或 PR 被关闭：可能写到已关闭的 PR 上 | 读任何东西之前先查 `state`，不是 `open` 就退出（§12.2） |
| P2 / 中（同上） | 排队期间 head 前进：旧的 signal 会对着新的 head 写 | 没有改成「把 head 传进去、不同就跳过」。action 不使用 signal 里的 head：它从 API 读 PR 此刻的文件和状态，所以写的是新 head 的推荐，与新 head 自己那次运行要写的相同；那次运行排在同一个并发组里，会把评论再更新一遍，已请求的 reviewer 不会重复请求。跳过能省一次计算，代价是 head 推进后带冲突的 push 从此得不到推荐（那种 push 没有 signal），而排到以后读到的内容本来就是对的 |
| P2 / 中 | `synchronize` 之后重算，当前 PR 上一轮请求的 reviewer 计入自己的负载而被降权，每 push 一次多请求一批人 | 负载里不计当前 PR 自己的请求（§10.2）；有测试 |
| P3 | `isdecimal()` 放行非 ASCII 数字：`٠` 通过「不全为零」的检查，变成 PR 0 | 改为正则（ASCII 数字、无前导零、最多 12 位）；有测试 |
| 高 | 远程 action 在 ASF 仓库里被允许名单拦下，文档没提 | README 与 §11、§12.2 写上允许名单的规则；listener 示例和 README 给出等价的本地写法 |
| 高 | `action.yml` 的输入说明和报错提示建议 fork PR 改用 PAT 或 App token | 去掉。按 ASF 政策，带写权限的 workflow 不跟着 PR 走；`workflow_run` 写法下 fork PR 用的就是默认分支 job 里的 `GITHUB_TOKEN` |
| 中 | POST 的应答丢了之后，`gh_api` 的重试会再发一条 | POST 不带重试地发；失败且是瞬时错误时，先列出评论，正文相同的就当作已经发了；明确的拒绝不重试（§12.2）。有测试 |
| 中 | `workflow_run` 下 checkout 的 `ref` 是 `github.ref`（分支名），job 排队期间分支前进时检出的不是 listener 所在的提交 | 改为 `github.sha`（这次运行的提交）；`pull_request_target` 下不变。评论里的说明行按读到的内容改写（§4） |
| 中 | `test_workflows.py` 对特权 job 的触发条件只比较了 `if:` 的前缀，接上一个恒真的子句不会被发现 | 已随上面代码审查第 14 条改为逐行比较 |
| 低 | README 把 fork PR 没有运行记录归因于「等批准」，没有证据；101 个里有一个没交代；ASF 的默认值是「一律要批准」而不是「第一次要批准」 | 在 iotdb 上全量测量后重写归因（§11）：延迟的原因没有记录，写的是「可能的原因」；合并状态未知的那 1 个写上了；默认值改正 |

### 12.4 2026-11-27 第三轮审查的发现与处理

第二轮的发现改完之后（提交 `ede659f`），交本地的 Codex 再审。常规审查 3 条（P1 一条、P2 两条）；对抗式审查的结论是
`needs-attention`（「Do not ship」），7 条（高 2、中 4、低 1）。常规审查的 3 条都在对抗式审查的 7 条里（第 1、2 条，和第 4 条的一半），
去重后 7 个问题，都改在提交 `af4c357` 里。「处理」一栏都是已完成的。

| # | 发现 | 处理 |
|---|---|---|
| 1 / 高 | 按 head 提交在打开着的 PR 里搜到「恰好一个」，不保证它就是触发运行的那个。两个 PR 共用 head 提交、触发的那个在 `find` 之前被关掉，搜索只列出另一个，评论和 review 请求落到它头上。把上限调大、答案带上标签，都拦不住「源头被排除在搜索之外」 | 查找先按运行号读这次运行（在哪个分支上、head 在哪个仓库、何时创建；读回的 head 提交必须等于事件里的），再把已关闭的 PR 搜进来。候选是 head 提交、分支、head 仓库都与这次运行相同的 PR；打开着的候选和运行创建之后才关闭的候选都可能是触发的那一个。恰好一个打开的候选、没有关闭的候选：就是它；候选多于一个：分不清是哪个，都不写；只有关闭的候选：也不写（§12.2）。没有采用「用 GitHub 给出的关联」：`github.event.pull_request` 为 null，fork PR 的 `workflow_run.pull_requests` 为空，同仓 PR 的那一份对共用 head 的两个 PR 是否都列出没有测过。也没有加「人工指定 PR」的触发方式：拿不准的那一次不推荐，作者再 push 一次就有了 |
| 2 / 高 | `/user` 读不到时，把任何以本 action 标题开头的 `[bot]` 账号的评论当成自己的；而 token 能编辑别人的评论，所以「编辑成功」证明不了评论是自己的。两个 workflow 共用 `github-actions[bot]` 和同一个标题时，清理旧评论的那一步会删掉别人的 | 认自己的评论不靠 `/user`，也不靠「能编辑」，改成三条都满足才算：GitHub 说 token 的账号写的（GraphQL 的 `viewerDidAuthor`；fork 上的探针运行里核对过，它对 token 账号写的是 `true`、对另一个账号写的是 `false`）、以本 action 的标题开头、以本 action 写的记录行结尾。标题相同而没有记录行的（旧版本留下的、别的 workflow 写的）不动，日志里说明是哪一条，然后另发一条新的。回答里没有 `viewerDidAuthor` 时报错退出，不猜（§12.2） |
| 3 / 中 | PR 的状态只在开头读一次，读完文件、打完分才写。期间 PR 被关闭、转回 draft、被 push，照样写；通知发出去收不回，而新 head 的运行可能因为有冲突根本不会开始 | 第一次写之前把 PR 再读一遍：已关闭、又是 draft，什么都不写；head 提交变了，按新的 head 把文件重读、重打分；目标分支变了，同样重读。最多读三次，前两次读完后都变了就什么都不写（§12.2）。最后一次读与写入之间的一瞬间抓不住（§11）。（第四轮改为最多读五遍，每一遍读完都变了就以 1 退出；已提交 review 的人也在第一次写之前再读一遍，§12.5） |
| 4 / 中 | 写请求的应答丢了。（a）编辑的重试用尽后一律改为新建，而编辑其实已经落地，同一个 job 留下两条评论。（b）新建的最后一次失败不先对账就报错，评论其实已经发出，运行却是红的 | （a）编辑的应答丢了由 `gh_api` 重发（编辑是幂等的），三次都失败就报错退出，**不改为新建**；只有被告知那条评论已经不在了（404）才不去编辑它（第五轮改为接着试更早的一条，全都不在了才新建，§12.6）。（b）新建的每一次瞬时失败之后——最后一次也是——先列出评论对账，本 action 的评论里有一条正文与要发的完全相同，就当作已经发了；列不出评论来对账也报错退出，不重发（§12.2） |
| 5 / 中 | `action.yml` 在 `workflow_run` 下显式交给 checkout 的提交（`github.sha`）可以恰好等于某个 fork PR 的 head 提交（fork 的默认分支与上游同步，PR 打到一个落后的分支），被 `actions/checkout` 的守卫拒绝，action 在打分之前就失败。远程形态，和示例里注释掉的本地形态，都中 | `workflow_run` 下不给 `ref`，checkout 用事件自带的 ref 和提交；`pull_request_target` 下仍然显式给 PR 的 base 提交（事件里有），checkout 的那道守卫保持不动（§12.2）。这一条是读 checkout 的源码得出的，没有在 GitHub 上复现；fork 上跑的是不给 `ref` 的版本 |
| 6 / 中 | `synchronize` 之后重跑会重新请求已经 review 过的人：GitHub 在 reviewer 提交 review 之后把他从请求列表里拿掉，只看列表就会再请求一次、再发一次通知。别的 PR 的负载变化还会让排名轮换，累计请求的人数超过 `top-n` | 每个 reviewer 每个 PR 只由本 action 请求一次，总共最多 `top-n` 个人。请求列表上的、已提交 review 的（含后来被 dismiss 的，不含还在写的）、本 action 之前请求过的，都跳过，并在评论里照实写是哪一种。「之前请求过」记在评论末尾的记录行里，那是唯一记着它的地方（§11） |
| 7 / 低 | README 把 `acff3c9` 那版 listener 在 fork 上的运行写成当前 listener 的证据，而当时的查找只在打开着的 PR 里按 head 提交搜、上限 100 | README 写明那一段运行的修订号，以及它与现在这版的差别（「What has been run on GitHub」） |

行为上的变化：**每个 reviewer 每个 PR 只请求一次**（以前每次运行都按当时的请求列表判断，已提交 review 的人会被再请求）；
**旧版本留下的评论不再被替换**（以前就地改写，现在另发一条新的，旧的留着）。

对抗式审查的「Next steps」三条：

- 「在 PR 路由和评论归属解决之前不要发布」：上面第 1、2 条。
- 「给生命周期变化、丢失的写应答、重复请求补回归测试」：第 3、4、6 条对应的测试见下面的证据。
- 「在 GitHub 上跑确切修订后的 listener 和本地形态的 checkout，用试运行和一个不点名任何人的独立写入检查，记下被测的修订和运行号」：
  见 §9 的 2026-11-27。

证据：

- **在 GitHub 上**：§9 的 2026-11-27。被测的是 `af4c357` 的副本。
- **测试**：见 §12.5，那里有提交 `af4c357` 之后的测试数和变异检查的结果；第三轮补的那几组测试
  （生命周期变化、丢失的写应答、重复请求）在那一轮的变异检查里都被抓住了。

### 12.5 2026-11-27 第四轮：自审、变异检查、独立审查

第三轮的发现改完之后（提交 `af4c357`），交 Codex 之前先做了三件事：以实现者的视角把分支上的改动从头读一遍；对测试做变异检查；
另起一个不给结论的独立审查——给它代码和事实，不给判断，让它自己找问题。

**自审的发现**：

| # | 发现 | 处理 |
|---|---|---|
| 1 | 请求 reviewer 的 POST 交给 `gh_api`，用的是默认的三次重试：应答丢失时，同一个人会被再请求一次、再收到一次通知。评论的 POST 已经不这么做了（§12.4 第 4 条），这一处漏了。通知发出去收不回 | 新增 `_ask`：POST 不带重试地发。每次瞬时失败之后——最后一次也是——先读 PR 的请求列表，人在列表上就当作请求成功了（日志写明应答丢了）；不在才重发，最多三次。明确的拒绝不重试，评论里照实写。列表读不到时运行失败（退出 1），不发评论：评论里无论把这次请求写成功还是写失败，都可能写错。边界见 §11 的三条 |
| 2 | `submitted_reviewers` 对作者账号已注销的 review（`login` 为 null）会在结果里放进一个空字符串 | 跳过没有 login 的行。行为上没有差别（空串不匹配任何候选），但测试要断言确切的集合，把空串写进期望值等于把它固化下来 |
| 3 | 「评论留下不动」的日志说这条评论「没有本 action 的记录行」。对旧标题的评论、末尾却有记录行的，说得不准 | 文案改为「以本 action 用过的标题开头，但不能确定是本 action 的」。这样的评论原来就不动，只是没有测试，补了一个 |
| 4 | 文档写「每个 reviewer 每个 PR 只请求一次，并且本 action 在一个 PR 上请求的总数不超过 `top-n`」，依据是评论末尾的记录行。评论没写成的那次运行——评论被拒、应答不明而对不了账、或者因为不知道某个请求落没落地而不写——在那之前请求成功的人不在记录里，下一次运行也不把他们算进名额，总数可以超过 `top-n`。代码从 `af4c357` 起就是这样，文档只写了「评论被删」这一种记录丢失的情形（记录完整的时候名额也会超，是下面独立审查的第 1 条找到的） | 文档写明（§4、§11、README）。补一个测试：评论被拒的那次运行请求了 2 个人，下一次运行又请求了 1 个，PR 的请求列表上一共 3 个，记录行里只有后一个 |
| 5 | 第 1 条的边界只写了「评论写不出去」这一条路径。另一条路径——不知道某个请求落没落地，运行失败——同样是在请求过人之后不留评论地结束：日志里没有说请求过的是谁 | 抽出 `_name_the_asked`，两条路径都调用。补一个测试：请求的应答丢失之后列表读不到，日志里有请求了谁 |
| 6 | 查找步骤把 API 的原样回答写进出错信息。字段之间换成 `U+001F` 之后（下面独立审查的第 2 条），日志里的字段粘成一串，看不出哪个是哪个 | 打印之前把分隔符换成空格（`${run//$sep/ }`）。README 和测试同步 |
| 7 | 两个测试用 `action.READS` 写期望的读取次数。`READS` 改成 99，测试照样通过：「读的次数有上限」没有测试守着 | 期望改成字面量 5：前四遍都变、第五遍稳定，照常推荐；五遍都变，以 1 退出 |
| 8 | 「评论的下一页说还有而没说从哪里接着读」的测试，替身对每次询问都回同一页。把守卫拿掉的变异会让测试死循环，而不是失败 | 替身里加一条：同一页问到第 3 次就断言失败 |

**独立审查**：另起的一个审查，给它代码和事实，不给结论。它读的是 `af4c357`，对照 `main`，不联网，复现用的都是真的 `gh`、`jq`、
`bash -e` 对着进程内的假 API。交来 9 条发现（前两条「中低」，其余「低」），每一条都对着代码核实过，「处理」一栏都已做完；
其中第 8、9a 两条是设计上的取舍，行为没有改，留给使用者定；第 9b 条不用改。它另外核对过、认为可靠的七处：查找只认「head 提交、分支、
head 仓库都与运行相同」的 PR，分支名里的特殊字符按字面比较；查找步骤在 `bash -e` 下的行为；`PR_NUMBER`、`RUN_ID`、
`HEAD_SHA` 的校验，`run:` 里没有别的表达式；评论的归属判断与写入；第一次写之前重读 PR；workflow 的接线（并发组、
checkout 钉到提交 SHA、两个 job 的权限）；review 请求的判断顺序和登录名的小写。

| # | 发现 | 处理 |
|---|---|---|
| 1（中低） | 名额只数之前运行请求过的人，这次运行请求成功的不算：记录行最多能记到 `2·top-n − 1` 个人。上表第 4 条管的是记录丢失的那一种，这一种记录是完整的 | 名额只看一处（`Requests.record`）：之前运行请求过的和这次运行请求的放在一起数，试运行也这样。补一个测试：记录里 1 个人、`top-n` 为 2 时，这次只再请求 1 个 |
| 2（中低） | 查找步骤用制表符分隔字段，`read` 把制表符当空白：连着的两个算一个，空的字段被吞掉，后面的字段往左挪。fork 已经删掉的 PR（状态 `CLOSED` / `MERGED`）在搜索的回答里，head 仓库的 owner 和名字都是空的，正是两个空字段；它被搜索按提交列出来时，整次查找报错 | 分隔符换成 `U+001F`，两处 jq 的 `join` 和两处 `read` 一起改。补测试：这样的行排在候选前面时不影响结果，搜索只列出它时照常答「没有打开的 PR」；两个 jq 过滤器交给真的 jq 跑（含空字段的行） |
| 3（低） | 文件读的过程中 PR 变了两次就放弃，以 0 退出，理由是「最后一次变化触发的运行会去推荐」。可 `pull_request_target` 的示例不带 `synchronize`，两种写法都不带 `edited`，这样的运行不一定有。§4 写的「变了三次」也与代码不符 | 最多读五遍，第五遍读完仍变了就什么都不写、以 1 退出（§4）。补两个测试 |
| 4（低） | 已提交 review 的人只在循环之前读一次。读文件的过程中提交了 review 的人已经不在请求列表上，会被再请求一次 | 改为读完文件之后、第一次写之前读一次，循环之前的那次去掉。补一个测试 |
| 5（低） | 请求成功之后评论写不出去，这些请求不在任何记录里（上表第 4 条），日志里也不说是谁 | 日志里写下请求了谁；上表第 5 条的另一条路径同样写。测试 2 个 |
| 6（低） | 两种写法都没有 `reopened`：关闭后重开的 PR 得不到推荐 | 两种写法都加上。`edited` 不加（§11） |
| 7（低） | 「还在写的 review 不算提交过」没有测试守着 | 单元测试已补（`test_reviewlog.py`），变异检查里被抓住 |
| 8（低） | 请求被拒的人不由排名靠后的人顶替。审查认为这条限制不合理：ASF 仓库里排在前面的常是提交很多的外部贡献者，请求不了，排在他们之后、其实是协作者的人就不会被请求 | 行为不改，当作取舍写进 README 和 §11，补测试钉住（排第四的人不被请求）。它的理由成立；顺延也有要回答的问题——排第四的人分数可能低得多，顶不顶、顶到第几名为止。改不改留给使用者定 |
| 9a（低） | `COMMENTED` 状态的 review 也算「已 review」：只留过一条评论的人不会再被请求，而正在写 review 的人会被请求。README 只写了「提交过 review」 | 行为不改，README 和 §11 写明。只把批准和要求修改算数是可以改的取舍 |
| 9b（低） | 运行自己的 `head_repository` 为空时，查找失败 | 不用改，审查也这么看：这只在 fork 在 signal 跑完之后被删时出现，GitHub 同时会关掉来自它的 PR，本来就不需要推荐 |

它另外列了三条不算缺陷的观察：

| 观察 | 处理 |
|---|---|
| `pull_request_target` 示例的 job 没有 `timeout-minutes`。job 挂住时会一直占着这个 PR 的并发组，新来的运行会把等着的那个顶掉 | 加了 15，与 `workflow_run` 示例的 `recommend` 一致 |
| `_our_comments` 在「还有下一页」而没说从哪里接着读时，会一遍一遍读同一页，直到 job 超时 | 报错退出（1），与其他「答案不能照着往下写」的情形一致。补了测试（上表第 8 条说的是它的替身） |
| 搜索接口的限流与别的接口分开计，离线确认不了 | 代码不用改：查询失败时这一步本来就失败。§11 已记 |

**变异检查**（脚本没有入库）：把三个 workflow 文件、`action.yml`、`action.py`、`reviewlog.py` 和 README 里的代码块逐处改动，每一处先跑
为那个点写的测试，通过了再跑更宽的一组。

- 在 `af4c357` 上跑了 230 处：210 处有为那个点写的测试失败；10 处那组测试通过、只有更宽的一组失败；10 处没有任何测试失败。
- **漏网的 10 处**，都补了测试：
  - `action.yml` 5 处——`fetch-depth: 0`、token 必填、`request-reviewers` / `dry-run` / `top-n` 的默认值。`test_core.py` 里对着 `action.yml`
    逐项断言，默认值同时对着 README 的输入表。
  - `submitted_reviewers` 1 处——还在写的 review 被算成已提交。
  - `fetch_pending_reviews` 2 处——只读第一页、login 不转小写。
  - `_our_comments` 1 处——旧标题、末尾有记录行的评论被当成自己的。
  - 「GitHub 数的文件数比读到的多」的提示 1 处。
  其中 `submitted_reviewers` 和 `fetch_pending_reviews` 原来只被集成测试间接测到，现在 `test_reviewlog.py` 里把 `gh` 换成替身
  直接测（顺带守住 10 页的上限）；其余几处补在 `test_core.py` 和集成测试里。
- **只有更宽的一组才失败的 10 处**：行为测试都在，是为那个点选跑的范围选窄了。8 处选的是 `test_reviewlog.py`，抓住它们的却是集成测试；
  2 处是查找步骤的变异，抓住它们的测试名字里没有选跑所用的关键字。选跑范围改对了；其中 4 处另外补了直接的单元测试。
- 自审的改动之后先加了 9 处变异：`_ask` 的 7 处（由 `gh` 自己重试、被拒绝后重发、应答丢了不对账、列表读不到当作没落地、
  不知道落没落地还继续、最后一次失败不报错、请求列表不转小写），「账号已注销的 review 算某人」1 处，和「还在请求列表上的人
  算进名额」1 处。受影响的 42 处在改完的代码上重跑，全部有为那个点写的测试失败。
- 独立审查的发现改完之后又加了 26 处，合计 265 处，全部重跑：262 处有为那个点写的测试失败；2 处只有更宽的一组失败；
  1 处没有任何测试失败。
  - **没有任何测试失败的 1 处**：拿掉循环之前那次「已提交 review 的人」的读取，行为不变——第一次写之前的那次读取已经把它盖住了。
    这是多余的一次 API 调用，去掉了：现在只在读完文件之后、第一次写之前读一次（§1）。
  - **只有更宽的一组才失败的 2 处**：一是试运行里请求成功的人不进名额——钉住它的只有更宽的一组里断言记录行的那个测试，
    「记录比 `top-n` 短」的测试加了试运行的一例。二是「不知道请求落没落地时日志不写请求了谁」——为它选跑的关键字只选中了
    「运行失败」的那个测试，检查日志的那个名字里没有 `review` 这个词；关键字改成 `cannot_tell_whether`。
  - 脚本原先把「一个测试也没选中」也算作抓住了，现在单独报出来（EMPTY）；这次没有出现。

**证据的边界**：整套测试（232 个）只在 macOS 上跑过——bash 3.2.57、gh 2.88.0、jq 1.7.1、Python 3.11.17。GitHub 托管的 runner
是 Linux、bash 5，那里跑过的只有 workflow 里的查找步骤（§9），整套测试没有在 Linux 上跑过。变异检查的脚本没有入库，
数字出自本机的运行记录。

### 12.6 2026-11-27 第五轮：Codex 第四轮、第二次独立审查、自审

§12.5 的改动提交为 `e77db82` 之后，交本地的 Codex 再审（常规、对抗式各一遍），另起第二个独立审查——同样只给代码和事实，
不给结论。按两边的发现改完，再以实现者的视角把改动读了一遍。

**Codex，第四轮**（提交 `e77db82`）：常规审查 4 条（P2 三条、P3 一条）；对抗式审查的结论是 `needs-attention`（「Do not ship」），
6 条（高 1、中 3、低 2）。常规审查的 4 条里 3 条与对抗式审查重合，去重后 7 个问题。「处理」一栏都是已完成的。

| # | 发现 | 处理 |
|---|---|---|
| 1 / 高 | 搜索只列出一个打开着的 PR，不等于它就是启动那次运行的。启动运行的那个 PR 此后关闭、搜索又没有列出它（搜索会漏：§12.2 记过，已关闭的 fork PR 12 个里漏了 1 个），另一个带着相同 head 的 PR——哪怕是运行开始之后才打开的——就会收到评论和 review 请求。README 说最坏的后果只是少一次推荐，说得不对 | 查找取每个 PR 的打开时间：在运行创建之后才打开的不算候选（§12.2），它那时还不存在，启动不了这次运行。这样能被写错的只剩同一秒内打开的 PR，并且要搜索恰好漏掉真正的那个（§11）。Codex 提的两条没有采用：用 GitHub 给出的运行与 PR 的关联（第三轮第 1 条说过的原因）；不用搜索，逐页列出全部 PR 再按 head 比对（每一次运行都要把仓库里打开的和关闭的 PR 翻一遍，而且同样要比打开时间，才排除得掉运行之后才打开的）。测试（`test_workflows.py`）：运行创建之后才打开的 PR 不算候选，打开着的、之后又关掉的各一例；与运行创建在同一秒打开的算；启动运行的那个 PR 关了、同 head 的另一个是之后才打开的，答 `closed`；只列出后者时答「没有」；按提交搜到的另一个 PR 是运行之后才打开的，不妨害认出真正的那个；打开时间不是预期的形状时这一步失败（4 例）；真 jq 的过滤器多带一个打开时间在运行之后的 PR |
| 2 / 中 | 请求在最后一次读请求列表之后才落地：评论把这个人写成「没能请求」，不进记录；下一次运行看到他在请求列表上，照实写「已在请求列表里」，不算进名额。名额空着一个，再请求一个人就超出了 `top-n`。`top-n` 为 2 时，第一次运行记下 1 个，另一个人落地晚了，下一次运行可以再请求两个 | 没确认的请求占一个名额（§4、§11）：评论不写「已请求」，也不写「没能请求」，写「不知道请求到没到 GitHub」并请人手动加；记录行里另记一节。下一次运行看请求列表和已提交的 review，定它落没落地。Codex 还建议把 timeline 上的 review 请求事件也当作对账的证据：没有采用，那要再读一个接口，而它对 fork PR、事件很多的 PR 是否完整，没有测过。第五轮 Codex 指出这里把它的用处说少了（§12.7）：事件带 `review_requester`，分得清是谁请求的 |
| 3 / 中 | （a）读到的文件是空的、没有人可推荐时，在再读 PR 之前就以 0 返回：读文件的过程中 PR 有了新 head，新 head 有人可推荐，却被跳过，默认的 `pull_request_target` 示例没有下一次运行。（b）已提交 review 的人在最后一次读 PR **之后**才读：读 review 列表的那段时间里 PR 关闭、转回 draft、被 push、被改打分支，照样按旧状态写 | （a）「没有文件」「没有候选」的判断挪到循环之后，和有人可推荐时一样先把 PR 再读一遍：关了就什么都不写，有了新 head 就按新的重读，五遍都变同样以 1 退出。（b）review 列表挪到每次读 PR 之前读，读 review 期间的变化由接着的那次读 PR 抓到；再读一遍文件时也再读一遍 review。测试：读 review 期间 PR 关闭、转回 draft、push、改打分支；什么都没读到的时候 PR 被 push、被关闭、转回 draft；什么都没读到而五遍都变 |
| 4 / 中 | README 说 PR 改打到另一个分支之后，「下一次提交或者重跑 job」推荐就跟上。默认的 `pull_request_target` 示例不在 push 时运行；重跑 job 沿用原事件，checkout 钉的是事件里的 base 提交：文件是 PR 现在的（对新 base 的 diff），模块和历史却取自原来的 base 分支，排名可能差很多 | 文档写明（README「Behaviour」）：signal 写法等下一次提交；`pull_request_target` 示例只能重跑，重跑读的是原 base 分支的模块和历史，评论里有一行说明读的是哪个分支（「事件里的 base 分支已经不是 PR 的目标分支」这种情形有测试）；加了 `synchronize`，下一次提交带来的是带新 base 的运行。重跑沿用原事件是 GitHub 的行为，读自它的文档，没有试过，列进没跑过的清单（§9、§11） |
| 5 / 低 | 运行在评论之前失败时，日志一律说「请求成功的人不在任何记录上」。评论的应答丢了的时候，评论可能已经发出，记录已经在 | 评论被 API 拒绝（`_Unposted`）才这么说；应答不明时说「不知道评论发没发出去：没发出去的话，不在任何记录上」。测试各一个 |
| 6 / 低 | README 说没跑过的路径「都由真实 `gh` + 假 API 的集成测试覆盖」。查找步骤的测试用的是替身 `gh`，`reopened` 和远程 action 的接线只有静态检查；清单里还漏了请求 reviewer 的对账 | README 按路径分别写明靠什么覆盖：真实 `gh` + 假 API；`bash -e` + 替身 `gh` + 真 jq，加上手工在真实数据上跑；对 workflow 文件的静态比对。清单补上，§9 同步 |
| 7 / 低（常规审查的 P3） | 列出的评论有两条，编辑最新的那条时被告知它已经不在了（404）：直接新建一条并返回，更早的那条留着，PR 上留下两条 | 404 就接着试更早的一条，编辑成功后照常删掉其余几条，全都不在了才新建。应答不明的编辑不试更早的：那次编辑可能已经落地，再动别的评论可能变成两条；运行失败，下一次运行接着编辑原来那条。测试两个 |

行为上的变化：**没确认落地的请求占名额**（§11）；**读到的文件是空的、没有人可推荐时，PR 再读一遍**（此前直接以 0 退出）；
报错里的 `changed 4 times` 改为 5（代码一直是五遍都变才退出）。

**第二次独立审查**：读的是 `e77db82`，对照 `main`，不联网，复现用的是真的 `gh`、`jq`、`bash -e` 对着进程内的假 API。
交来 3 条发现（低—中 1 条、低 2 条），每一条都对着代码核实过；「处理」一栏都已做完。它另外核对过、没有发现问题的：
`_ask`、`Requests.record` 的名额、五遍读取的上限、`_our_comments` 的游标保护、已注销账号的 review，以及查找步骤在 `bash -e`
与 `-eo pipefail` 下的行为（51 个查找测试各全过；本机没有 bash 5，bash 5 下是按手册推断的，runner 默认 shell 的选项没有核实，
两种选项下行为相同）。

| # | 发现 | 处理 |
|---|---|---|
| 1（低—中） | `_ask` 有两条分支没有测试守着，两个变异体下集成测试全过：最后一次失败之后不读列表、直接抛错（回归后，第三次才落地而应答丢失的请求被写成「没能请求」，不进记录，而人已经在请求列表上）；列表照读，但只在应答丢失时采信（回归后，GitHub 执行了请求却回 502 的，同一个人被请求两次） | 补两个测试：前两次 502、第三次落地而应答丢失，评论不写「没能请求」，记录行里有他；GitHub 执行了请求却回 502，每个人只请求一次。两个变异体加进变异检查 |
| 2（低） | 文档说「连续四遍都变了就退出 1」，代码是五遍都变才退出；报错写 `changed 4 times`，实际变了 5 次 | 报错改为按 `READS` 写，测试钉住 `changed 5 times`（上一轮已改）；README 和本文件的措辞这一轮改 |
| 3（很低） | 三处文档说的比断言的多：一个测试的 docstring 说「带着查询串读」，断言里没有查询串；一个测试说「按那一次读到的文件打分」，没有相应的断言（另一个测试守着这一点）；README 说 `top-n` 约束不住的「那一种情形」，Behaviour 里列了两种 | docstring 改对（上一轮已改）；那个测试加了断言：最后一次 push 连文件一起换掉，评论的表格和请求都是按新文件来的；README 改成复数 |

它列为设计取舍、没有要求改的几条——对账只看当时、评论没写成的运行不留记录、被拒的人不由后者顶替、`COMMENTED` 算已 review——都记在 §11。

**自审的发现**：

| # | 发现 | 处理 |
|---|---|---|
| 1 | 运行在写评论之前失败——请求列表读不到，或者评论没发出去——日志只点名这次请求成功的人。这次运行里没确认的请求没人提，而它连记录都没有，下一个人只能从日志知道有这回事 | `_name_the_asked` 也点名没确认的请求（按原因分组），并说记录在不在。测试三个：请求列表读不到；评论被拒；评论的应答不明 |
| 2 | 只评论模式把上一条评论里的「没确认」原样带进新评论：不核实它落没落地。评论更新之后，上一条里的提醒（「请手动加」）没有了，记录行里却还占着名额 | 只评论模式也核实，为此读 review 列表：人在请求列表上或已提交 review，改记为请求过；两处都没有，名额放出来，日志里写明。测试两个（落地了、什么都没留下） |
| 3 | 测试的期望有几处写错，不是代码的问题：以为排在前 `top-n` 之外的人也会在评论里被点名；用一天的窗口让新 head 没有候选，结果第一次读取也没有候选 | 期望按实际行为改。「没有人可推荐」改用没人提交过的模块（`java/c`）来构造。写期望之前先确认 `top` 里有谁 |
| 4 | 「五遍读完稳定下来」的测试没有断言写出去的是哪一份文件，和上表第 3 条是同一个缺口 | 最后一次 push 连文件一起换掉，断言表格和请求 |

**变异检查**：在 `e77db82` 上 264 处全部重跑（基线 195 个通过），264 处都有测试失败。事后核对，其中 1 处（「查找只认事件给的
head 提交，不读运行对象的」）的变异体本身不解析，测试失败是因为这个，不算数：清单里改正了这一处，并且每个变异体先检查能解析
再跑。第二次独立审查那两个存活过的变异体是补了测试之后加进去的，都被抓住。这一轮的改动提交之后又跑了 309 处（在 `6aeb572`
上，§12.7）：2 处没有任何测试失败，当时各补了测试——其中一处补得不对，没有守住，§12.7 末尾记了改正；1 处只有更宽的一组才失败。

### 12.7 2026-11-27 第六轮：Codex 第五轮、查找改用 REST 列表

§12.5、§12.6 的改动提交为 `6aeb572` 之后，交本地的 Codex 再审（常规、对抗式各一遍）。常规审查 3 条，都是 P2；对抗式审查的
结论是 `needs-attention`（「Hold 6aeb572」），4 条（高 1、中 2、低 1）。常规审查的 3 条里 2 条与对抗式审查重合，去重后 5 个问题。
每一条都先对着代码核实过再动手。「处理」一栏都是已完成的。

| # | 发现 | 处理 |
|---|---|---|
| 1 / 高 | 查找按 head 提交搜索，而搜索会漏掉已关闭的 PR（§12.2 记过：12 个里漏 1 个）。两个 PR 共用 head 提交和分支，启动运行的那个在查找之前关了、搜索又没列出它，另一个就被当成启动运行的那个，收到评论和 review 请求。两个 PR 都在运行创建之前打开的话，按打开时间排除帮不上忙——README 和本文件把那条规则说成能把这种情况挡住，说过了 | 查找不再用搜索，改为 REST 按 head 列出 PR（`GET /repos/<owner>/<repo>/pulls`，`head=<所有者>:<分支>`、`state=all`，逐页读完）。列表是 GitHub 自己的，不是索引：2026-11-27 在两个仓库最新的 60 个 PR 上 60/60，head 分支已删的照样列出（§9）。列表给出每个 PR 现在的 head，push 过的 PR 自然被排除，所以不再隔 10 秒问三遍，只问一次。列表失败、某一页失败、某一行不是预期的形状，这一步都失败。Codex 的另一个建议——要求 GitHub 给出运行与 PR 的关联，给不出就保持只读——没有采用：fork PR 的运行没有这种关联（运行对象的 `pull_requests` 为空，§9），保持只读等于不给 fork PR 推荐。改后的脚本在上游 74 个真实运行上的结果见 §9。残余见 §11：列表不全时仍可能写错 PR，没有找到别的证据来源 |
| 2 / P2 | 目标分支有了新提交时，PR 的 head 和目标分支名都没变，diff 却换了（叠在另一个 PR 上的 PR，下面那个合并了）：读到的文件列表是旧的，名额可能花在 PR 已经不含的模块上 | `_pr_info` 多读一项目标分支的顶端（`GET /repos/<owner>/<name>/commits?sha=<分支>` 的第一条），每读一遍 PR 读一次；顶端动了就重读文件，五遍都动同样以 1 退出（§4）。没有用 Codex 提的 PR 对象里的 `base.sha`：2026-11 在 GitHub 上看，多数打开的 PR 上它不是分支顶端，而是 merge base。顶端动了 diff 未必变，这条偏保守：可能多重读一遍，读得慢的仓库里连续五遍都在动，运行以 1 退出、什么都不写。读不到顶端（404，或者不是 40 位十六进制）也让运行失败：读不准就看不出动没动。只对打开着的 PR 读，已关闭的 PR 不读——它的分支可能已经删了，也没有东西要写进它。测试：顶端动了重读；五遍都动以 1 退出；只读目标分支，不读别的分支；已关闭的 PR 不问顶端；404 的报错说的是分支不在，不指向 token；顶端不是提交，在读任何文件之前失败 |
| 3 / 中 | 请求的 POST 第一次回 502，紧接着读请求列表没有这个人，之后某一次被明确拒绝（403、422）：`_ask` 把此前的不确定丢了，按「没能请求」处理，不占名额。可第一次其实可能已经落地：下一次运行看到他在请求列表上，算「已在列表上」、不占名额，`top-n` 为 2 时就能再请求第三个人 | 三条写入路径收进 `_write_once`。重试被拒、而此前有一次应答不明的，不算明确被拒：先读请求列表对账。人在列表上，当作做成；不在，按应答不明的那一次处理——算没确认，占一个名额，评论请人手动加（§11）。日志里记一句重试被拒。测试两个：第一次 502、第二次 403、列表上没有，记录行里有他、记在没确认一节；第一次 502、第二次 403、列表上有他，当作做成 |
| 4 / 中 | 对账时，action 先读已提交的 review，后读请求列表。有人在这两次读之间提交了 review：第一份回答里没有他的 review，第二份里没有他的请求（提交 review 会让 GitHub 把他从请求列表上拿掉）。上一次运行没确认的请求其实落了地，这次对不上账，名额被放出来、让给别人——他已经被请求过、也 review 完了，`top-n` 就超了 | 「在请求列表上」按两份列表判断：读文件之前那次读 PR 的，和最后一次读 PR 的，哪一份上有都算。`top` 里的人先判「已 review」，再判「已在列表上」。测试三个：没确认的人在这两次读之间提交 review，下一次运行把他记为请求过，不再请求，名额不放给别人；请求在这两次读之间被撤掉的，也不再请求；读 review 的期间 PR 被改打到另一个分支，按新的重读 |
| 5 / 低 | 评论的 POST 可能落地了而应答丢了，紧接着的列表没看到它，重试又被拒：`_create_comment` 抛 `_Unposted`，日志说「不在任何记录上」。可后来的拒绝只说明重试失败。编辑那条路径按最后一次错误分类，同理 | 评论的新建和编辑走同一个 `_write_once`：`_Unposted` 只在每一次尝试都被明确拒绝时抛；有过应答不明的尝试、又对不上账的，按应答不明处理——运行失败，日志说「不知道评论发没发出去」。测试四个：新建的应答丢了、重试被拒，评论在，当作已发；评论不在，日志说的是不知道在不在记录上；编辑的两种各一个 |

**Codex 对答复的 12 条说明**，逐条：

| # | Codex 说的 | 处理 |
|---|---|---|
| 1 | 按打开时间排除的规则本身是对的，要修的是更早的那个 PR 的情形（上表第 1 条）。`tests/test_workflows.py` 里说成「漏掉启动运行的 PR」的那个用例其实把它列了出来，带另一个提交的第二行即使没有这条规则也会被排除 | 查找步骤的测试按 REST 列表版重写，用例的描述与断言逐个对过 |
| 2 | 每次尝试都应答不明时占名额是对的；上表第 3、4 条是另外两种超出的方式。放出来的名额，那个人排得够高还会被请求。手动加进 Reviewers 框的人也会变成永久的已确认名额，要写进文档。§12.6 第 2 条低估了 timeline 事件 | 文档写了（§4、§11）。§12.6 第 2 条已更正：timeline 事件带 `review_requester`，分得清是谁请求的（2026-11-27 实测，§9）；仍然没有改用它来对账 |
| 3 | 同意：什么都没读到时的那几次读 PR 是对的 | — |
| 4 | 读 review 期间的关闭、转回 draft、push 都抓得住。§12.6 说「读 review 期间被改打分支」也有测试，实际那个用例是在读文件期间 | 补了读 review 期间被改打分支的测试（上表第 4 条）；§12.6 第 3 条的那句话现在是对的 |
| 5 | 读的分支不是目标分支时，只对 `pull_request_target` 闸门，`workflow_run` 保持照常请求。重跑沿用提交和 ref 是 GitHub 的文档明确写的，事件负载里的 PR base 也沿用是推断 | 代码就是这样：`pull_request` 与 `pull_request_target` 都闸门（两种事件下盘上的都是事件里的 base 提交），`workflow_run` 照常请求。文档按它说的把文档事实与推断分开写了（§11） |
| 6 | 评论的每一条路径上，「直接被拒」与「全部应答不明」已有测试区分；上表第 5 条说的是混合的情形 | 补了测试（上表第 5 条） |
| 7 | 三层测试的区分是对的。README 里沿用下来的「不泄漏」说法超出了回测协议 | README、`scripts/backtest.py` 和 `scripts/tune.py` 的说明文字都改了（§5、§11） |
| 8 | 404 时试更早的一条、应答不明的编辑停下都是对的。README 对「删掉其余几条」的承诺要加限定：删除可能只告警，留下重复 | README 改了（「Behaviour」第一条） |
| 9 | 同意：两个重试的测试与五遍读取的断言 | — |
| 10 | 失败时的日志、只评论模式下的对账都有测试。§1 说「列表读不到也占名额」不对：那种运行在写记录之前就失败了。README 与 §11 要把对账限定在之后读到文件、有候选的那次运行上，空结果在对账之前返回 | §1 与 §11 已改 |
| 11 | §12.6 末尾说结果记在本节末尾，文件却到此为止 | 结果记在下面 |
| 12 | 24 个运行的账目是对的。4 个运行如果只有「搜索列 0 条」这一项证据，应当照实说，不要说成「提交不在任何 PR 里」 | §9 已改 |

**自审的发现**：

| # | 发现 | 处理 |
|---|---|---|
| 1 | 编辑评论的应答丢了，由 `gh_api` 原样重发。编辑是幂等的，重发本身无害；但重试被拒时按最后一次错误分类，会把已经落地的编辑说成「不在任何记录上」（上表第 5 条的编辑一半） | 编辑走 `_write_once`：应答丢了先读回那条评论，正文已经是这次要写的，就当作做成；没有才重发。原先断言「原样重发」的那个测试改写了 |
| 2 | 读的分支不是目标分支时不请求 reviewer，这个闸门有四个边角：只评论模式下，评论该写的是 `request-reviewers: false` 那句，而不是这次没有请求的原因；试运行要说明这次不会请求；闸门的运行也核实早先没确认的请求，否则上一条评论里的提醒会在更新时丢掉；读文件的过程中被改打分支的运行同样不请求 | 四处都按这样实现，各一个测试 |
| 3 | 顶端读不到时的报错：分支名取自 PR 的回答，不在的是分支，报错不要带「token 可能没有权限」那句；分支名原样传，SHA 不分大小写 | 404 的报错说分支不在，不带 token 那句。测试三个 |

**补的测试**（都在上面点名）：`tests/test_gh_integration.py` 多了 46 个用例——action 的路径和目标分支顶端的 29 个函数 37 个用例，真 `gh` +
假 API 的查找步骤 5 个函数 9 个用例，原先断言「编辑应答丢了原样重发」的那个改写了；`tests/test_workflows.py` 里查找步骤的 4 个按
新脚本重写、新增 5 个，用例从 75 个到 85 个。整套从 273 个到 329 个。假 API 多了按运行号读运行对象的路由，按 head 列 PR 的那条
逐页回答，拒绝与失败可以指到列表的某一页上。

**变异检查**（§12.5 的做法，脚本没有入库）：清单从 309 处到 355 处。删 13 处——查找不再搜索，改搜索那几处没有可改的了；26 处
要改的文本跟着代码走；新增 59 处：查找 22、`_write_once` 与评论 12、闸门 8、目标分支的顶端 10、两份请求列表 4、其它 3。

- 在 `6aeb572` 上先跑了 309 处（基线 236 个通过）：306 处有为那个点写的测试失败；1 处只有更宽的一组失败；2 处没有任何测试失败。
  - **只有更宽的一组才失败的 1 处**：「评论被删了运行照样成功」，选跑的关键字没选中断言它的那个测试。选跑范围改了。
  - **没有任何测试失败的 2 处**：「没确认的请求不占名额」，补了测试，这一轮抓住了；「记录行里 `; unconfirmed:` 之后的内容不限成
    login 列表」，§12.6 末尾说补了测试，其实没守住，见下一条。
- 本节的改动写完之后跑了 355 处（基线 292 个通过）：354 处有为那个点写的测试失败；1 处没有任何测试失败；没有只有更宽的一组
  才失败的，也没有落不上的。
  - **没有任何测试失败的 1 处**：就是上面那条。当时补的三行反例在 `; unconfirmed:` 前多了一个空格，测的是另一种畸形——
    原代码和改过的代码都拒绝它们。改正这三行，另加两行，并在「认评论」的集成测试里放一条记录被人改过的评论：整条评论不当作
    本 action 的，不去动它。补完单跑这一处，抓住了。
- **测过、没有加进清单的等价变异 1 处**：列表的 jq 过滤器去掉 `map(tostring)`。gh 2.88.0 自带的 jq 里，`join` 把数字转成文本、
  null 当空串，输出逐字节相同（假 API 给的 PR 号是 JSON 数字）。
- 在提交上的那一遍，结果补在本节末尾。

**行为上的变化**：

- **没确认的请求占名额**，重试被拒、而此前有一次应答不明的那种也算（此前只有三次都应答不明才占）；
- **对账看两份请求列表**，已提交 review 的人先判（§11）；
- **目标分支的顶端动了会重读**；目标分支不在了，或者顶端读回来不是提交，运行失败（§4 的退出码）；
- **改打到另一个分支之后重跑 `pull_request` / `pull_request_target` 的 job，不再请求 reviewer**（§11）；`workflow_run` 照旧；
- **查找改为 REST 按 head 列出 PR，只问一次**（§12.2）；
- **编辑评论的应答丢了不再原样重发**，先读回来对账；
- **日志**：重试被拒、而此前有一次应答不明的，说「不知道评论发没发出去」，不再说「不在任何记录上」。

**措辞更正**：回测从「不泄漏」改为照实说——只用 PR 创建时刻之前的数据，这是按时间戳截断，有边界；与 action 的差别是三处，
不是两处（§5、§11）。README 同步。
