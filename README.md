> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 港区报关窗口告示索引

港区报关经办员提交报关窗口值台变更告示，服务返回按签发生效时点检索的报关柜台。每条建议带有效版本、检索来源和观测状态。符合申报级别，且窗口已经完成开台登记。

## 本地运行

```sh
export PYTHONPATH=src
python3 -m quaybulletin demo
python3 -m quaybulletin demo --dirty
python3 -m unittest
pytest -q
```

`demo --dirty` 使用独立的临时库，先查询登记册，再签发含错误行的增量、变更限制与观测值，最后展示变化前后的结果与拒绝原因。

## 查询与发布

```sh
python3 -m quaybulletin seed
python3 -m quaybulletin notice '夜班报关' --request-id local-example
python3 -m quaybulletin versions
python3 -m quaybulletin serve --seed
```

`--input` 可以读取由 `working_register.json` 的 `query` 对象另存的请求。`load` 接收登记、签发、恢复、词典、限制和观测 JSON。

### 词典更正撤回

当某版词典更正让“夜班报关”一类叫法检索到错误柜台时，值台管理员提交撤回单，由系统用真实查台结果核对每条 `checks` 中登记的接办柜台，裁定最小撤回范围（只摘错指行 / 外科式补回正确映射并保留后签叫法 / 整版回退），再签发新的词典世代。完整场景（错指更正 → 共用短语段的后签叫法 → 裁定 → 重试 → 归档回执）可直接运行：

```sh
PYTHONPATH=src python3 scripts/demo_withdrawal.py
```

撤回单是一份带 `order_id` 的版本化 JSON，经管理入口提交（HTTP 需 `SEARCH_OPERATOR_KEY`）：

```sh
python3 -m quaybulletin --db state/desk.sqlite3 load withdraw withdrawal.json
curl -fsS -X POST http://127.0.0.1:18202/api/admin/withdraw \
  -H 'Content-Type: application/json' -H "Authorization: Bearer $SEARCH_OPERATOR_KEY" \
  --data @withdrawal.json
```

工单字段包含 `order_id`、`expected_generation`、`effective_at`、可选 `correction_generation`/`entries`/`baseline_generation`/`restore_entries`，以及至少一条 `checks`（`text` + `registered_desk`，可选 `match`、`at` 与查询过滤）。同一 `order_id` 的超时重试只生效一次（重复请求返回 `duplicate: true`，同单号异载荷返回 `withdrawal_order_conflict`）；没有候选范围能满足全部登记核对时返回 `withdrawal_scope_unresolved`，不留下版本或工单。词典换版后普通回读仍按 TRAP-54 返回 `edition_changed`，`python3 -m quaybulletin receipt <request_id> --archive` 或 `GET /api/notice/receipt/archive?request_id=…` 返回不可变的当时回执，保留当时使用的叫法改写与柜台。字段约定见 [接口与运行数据](docs/SPEC.md#词典更正撤回)，裁定场景见 [数据处理](docs/DEPTH.md) 的 TRAP-55～TRAP-58。

## Compose

```sh
docker compose up --build -d
curl -fsS http://127.0.0.1:18202/healthz
curl -fsS http://127.0.0.1:18202/routes
docker compose exec app python3 -m quaybulletin demo --dirty
docker compose exec app python3 -m unittest
docker compose down
```

使用 `POST /api/notice` 提交查询，`GET /api/notice/receipt?request_id=…` 回读判断，`POST /api/notice/feedback` 记反馈。变更接口需要 `SEARCH_OPERATOR_KEY`。通过 `SEARCH_READER_KEYS` 配置可读取授权条目的身份。两项均由环境注入。查询与管理的字段字典见 [接口与运行数据](docs/SPEC.md)。
