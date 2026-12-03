# 港区报关窗口告示索引接口约定

## 查询

请求使用 JSON 对象。`request_id` 在同一读者下唯一，完全相同的重试读取已签发回执。`subject` 关联同一次业务，`text` 是原始查询。`district`、`category` 可限制地区与单证类别，`desk_grade` 描述请求规格。`amount` 与 `limit` 为正整数。`from_request` 关联本读者同一业务的前序回执。

`at` 是 UTC Unix 秒，可省略。目录、词典和观测取当时版本。历史请求仍需通过现在的授权和禁令。目录条目、关闭令和有效期均使用 `[opens, closes)`。

## 目录与限制

一个目录条目由 `identifier`、`title`、`detail`、`source`、`district`、`category`、`tags`、`audience`、`opens`、`closes`、`capacity`、`desk_grade`、`quality`、`fallback`、`flags` 和 `partner` 给出。`sequence` 为来源端单调游标，`upsert` 替换条目，`withdraw` 保留游标并移出当前目录。`fallback` 的单位为 min，在没有可用观测时使用。符合申报级别，且窗口已经完成开台登记。

`POST /api/admin/stage` 使用 `draft, expected_generation, changes` 准备增量，`publish` 使用 `draft, effective_at` 签发，`restore` 使用 `target_generation, expected_generation, effective_at` 恢复旧内容并保留当前游标。相同编号和版本的相同操作可重试，提交到旧世代会得到 409。`restrictions` 用 `rules` 全量替换现行限制，包含 `kind, selector, subject, opens, closes, reason`。授权的 `subject` 为 `principal:role`，角色须出现在条目 `audience`。

## 检索与在线特征

主通道采用BM25L 长文修正，只统计可见且通过准入的目录。第二候选来源为 `dispatch_tags`。系统以 `weight / (rrf_floor + rank)` 合并两个通道，原始分数不跨通道直接比较。名次和平分按标识稳定打破。

`observations` 用 `rows` 追加 `queue_minutes`，包含 `identifier, field, sampled, received, schema, unit, value, origin`。`lexicon` 用 `entries` 提交 `source, target, priority, scope`。两者均带 `expected_generation` 与 `effective_at`。第 2 版使用 min，第 1 版的 s 按 `legacy_factor` 转换。采样与交付两时刻都不晚于查询时才可用，并受 `feature_ttl` 约束。在最近一次巡检的同采样分钟内用中位数降低误测影响。

## 签发与反馈

`customs_desks` 是最终列表，`selection` 是给港区报关经办员的业务摘要。`rejected` 给出过滤原因汇总，未授权条目不参与候选统计。`binding` 记录目录、词典、限制和观测版本。上游换版后旧回执返回 `edition_changed`，客户端以新请求编号重新查询。反馈字段为 `request_id, action_id, kind, item_id, note`，同一 `action_id` 可安全重试。

## 词典更正撤回

`POST /api/admin/withdraw`（同样需要 `SEARCH_OPERATOR_KEY`；进程内入口为 `desk.manage('withdraw', order)` 或 `desk.withdraw(order)`，CLI 为 `python3 -m quaybulletin --db … load withdraw order.json`）提交一张撤回单。字段：`order_id`（撤回单号，全局唯一）、`expected_generation`（当前 `lexicon` 头世代）、`effective_at`（撤回生效时刻）、可选 `correction_generation`（被撤回的词典更正世代）或 `entries`（显式指认的错指行）、可选 `baseline_generation`（更正前代，缺省为 `correction_generation-1`）、可选 `restore_entries`（显式补正叫法）、`reason`，以及至少一条 `checks`。每条核对项含 `text`（查台叫法）、`registered_desk`（登记的接办柜台，也接受 `registered`/`expected_desk` 等别名或列表）、可选 `match`（`top` 缺省或 `contains`）、`at`（核对时刻，缺省取 `effective_at`）以及查询过滤字段 `scope/district/category/desk_grade/amount/limit/actor`。

系统对四组候选范围分别用真实查台管线试算：`retain_all`（原样保留，仅作证据）、`remove_correction`（只摘除被指认的更正映射）、`surgical_restore`（摘除错指映射并补回更正前同叫法映射，保留误改后另签且能独立指向正确柜台的叫法，包括与错指叫法共用短语段的后签叫法）、`restore_generation`（整版回到更正前代）。选择全部核对项都符合登记柜台、且爆炸半径最小的候选，把裁定后的规则集追加为新的 `lexicon` 世代；响应含 `edition`/`lexicon` 标记、`scope`（`mode` 与 `removed_rules/added_rules/restored_rules/retained_rules`）、`checks`（每项的实际首台、全部结果、改写跨度与是否符合）和 `candidates`（各候选的核对矩阵）。没有任何候选能使全部核对符合时返回 `withdrawal_scope_unresolved`（422）且不落任何版本与工单。

同一 `order_id` 的完全相同载荷重试（含客户端超时后的重试）只生效一次：首次签发后工单与新词典世代在同一事务落库，重试返回原裁定并带 `duplicate: true`；同单号不同载荷返回 `withdrawal_order_conflict`（409）。

词典换版会让在线回执校验返回 `edition_changed`，但回执本身不可变。`GET /api/notice/receipt/archive?request_id=…`（或在普通回读上加 `&archive=1`，CLI 为 `receipt <request_id> --archive`，进程内为 `desk.receipt_archive(broker, request_id)`）按读者隔离返回当时的回执快照，其中 `query.replacements` 保留当时使用的叫法与目标，`customs_desks` 保留当时裁定的柜台，`binding.query_editions` 保留当时的词典世代。
