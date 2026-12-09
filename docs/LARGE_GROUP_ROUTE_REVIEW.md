# 大团路线复核（Large-Group Route Review）

早班织篮（`basket-stop`，craft `basket`）摊接待了八个八人以下小团，全部观摩成功；两个十二人大团却早退（`left_early`）。竹编（`bamboo-stop`，craft `bamboo`）的两个十二人大团一成一败。人数规则更新为**八人以下（`small`，`party_size <= 8`）与十二人（`twelve`，`party_size == 12`）分档**，按全档混合证据得到的旧排名作废；第三批十二人仍按旧排名排在织篮，需要一次出发前复核。

复核在 14:45（`53100` 秒）接驳约束下比较两条路线：改竹编开场晚 8 分钟（`start_delay_seconds: 480`，或候选窗 `from` 相差 480 秒），十二人团体的接驳票可改签（`rebookable: true`），因此竹编对该团仍可履约；但散客不能改签，错过 14:45 要再等一班（回执记录 `walkin_shifts_wait: 1`）。织篮的十二人档证据为 0 成功 / 2 早退（Beta(2,2) 平滑留存率 `1/3`），竹编为 1 成功 / 1 早退（`0.5`）。两条路线都可履约，服务按新分档规则给出**唯一接续 `bamboo-stop`（改走竹编）**，并在固化回执的 `alternative_loss` 中写明未选的织篮路线的另一方损失：十二人档早退风险 `2/3`，相当于约 `8` 名团员 / `0.667` 个十二人团预期重演早退。

## 动作

|  动作（规范名） |  说明 |
| --- | --- |
| `review-large-group-route` | 执行大团路线复核并固化唯一接续；同 `review_id` 同输入重试返回 `reused: true`，不新增任何样本或第二条复核 |
| `read-large-group-review` | 按 `review_id` 回读固化回执（含双方分档证据、计划、接驳、损失与原编号观摩） |
| `list-large-group-reviews` | 列出复核，可选 `scope`、`limit`（1–100） |
| `summarize-large-group-observations` | 按分档/路线汇总旧观摩；集合式 SQL，200 条返回在 1 秒以内 |
| `lookup-large-group-observations` | 按原始回执号/事件号回查观摩明细，解析不到的编号进入 `missing_refs` |

兼容别名（同一处理函数，CLI 与 HTTP 自动暴露）：`large-group-route-review`、
`review-large-group-routes`、`large-group-route-recheck`、`recheck-large-group-route`、
`review-group-route`、`issue-large-group-route-review`、`read-large-group-route-review`、
`read-large-group-route`、`get-large-group-route-review`、`large-group-summary`、
`read-large-group-summary`、`large-group-observation-summary`、`summarize-group-observations`、
`read-large-group-observations` 等。Python 侧另有 `service.domain.large_group_route`、
`service.domain.group_route_review`、`service.domain.route_review` 兼容模块。

## 复核请求字段

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `review_id` | 是 | 复核回执标识，`[a-z0-9][a-z0-9._-]{0,63}`；别名 `run`/`id`/`receipt` |
| `scope` | 是 | 来源范围，如 `market-street` |
| `at` | 是 | 决定时刻（与来源帧同一时间基准的秒值），不得早于当前发布代际 `event_time` |
| `party_size` | 是 | 本批人数（1–200）；自动分档，也可用 `party_tier`/`tier` 显式指定 |
| `original_stop` | 是 | 第三批当前排队的原站（织篮 `basket-stop`）；兼容 `queued_stop`/`standing_stop`/`original` |
| `alternative_stop` | 否 | 备选路线（竹编 `bamboo-stop`）；缺省取活跃版中排序后的第一个其他候选 |
| `observation_refs` | 是* | 旧观摩的**原编号**列表：可为回执号（`morning-basket-large-01`）或反馈事件号（`ev-basket-large-01`），也可是 `{receipt,event,party_size,tier}` 对象；缺省时按 `scope`+当前 epoch 全量回查 |
| `connection_at` | 否 | 接驳发车秒值（14:45 = 53100）；给出后计算 `catches_connection`/`gap_seconds` |
| `start_delay_seconds` / `start_delay_minutes` | 否 | 备选路线相对原站的开场延迟（叙事为 480 秒 / 8 分钟） |
| `rebookable` | 否 | 团体接驳票是否可改签，默认 `true`；不可改签且赶不上接驳的路线将被排除 |
| `connection_headway_seconds` / `headway_minutes` | 否 | 散客下一班间隔，默认 1800 秒 |
| `walkin_count` | 否 | 受影响散客数（仅留存于 `tradeoff`） |
| `lane` / `accessible` / `slot` / `minutes_left` / `previous` | 否 | 与 `suggest-next-craft-stop` 一致的车道、无台阶、时间窗与已访工艺过滤 |
| `strict_refs` | 否 | `true` 时任一原编号查无记录返回 404 `unknown_observation_ref`；默认宽松并在 `missing_refs` 报告 |
| `loss_weights` | 否 | 损失权重 `{early_exit:100, delay_per_minute:2, rebook:0, walkin_shift:20}` |

## 决策规则（唯一接续）

1. **可履约过滤**：沿用 `strategy.available`——最新帧 `fresh` 且 `ready`、车道匹配、无台阶要求满足、未访问过该工艺、演示结束不超过候选窗与 `minutes_left` 预算、余位 ≥ `party_size`。
2. **接驳安排闸门**：给出 `connection_at` 时，路线能赶上接驳，或团体 `rebookable`（可改签）才视为可行；散客等待一班计入该路线成本与警示，但不否决可改签团体的路线。
3. **新分档证据优先**：仅统计与本批同档（`twelve`）且由 `observation_refs` 原编号回查出的已标注观摩，用 `events.rate(..., 2, 2)` 平滑留存率；**全档混合的 `pooled_evidence_voided` 只作旧排名留档，不参与选择**。
4. **唯一排序键**：`(-tier_rate, 能否赶上接驳, 计划开始秒, key)`。比率相同则优先赶上接驳、延迟更小、key 字典序，因此结果永远唯一且可复现（与请求桶无关）。
5. 没有任何可行路线时返回 `409 no_viable_large_group_route`，且不写入复核行。

## 回执关键字段

- 唯一去向：`decision`（`keep_original` / `switch_alternative`）、`continuation` /
  `unique_continuation` / `destination` / `final_destination` / `selected` / `winner`
  均为同一个候选 key；`kept_original`、`switched_alternative` 布尔位。
- `routes[]`：每条路线的 `tier_evidence`（分档计数/平滑率/原始率/是否达到 `min_sample`）、
  `pooled_evidence_voided`（作废的旧混合排名）、`plan`（计划起止、等待分钟、余位、过滤原因）、
  `capacity_record`（原帧代际/序号/余位快照）、`connection`（接驳缺口、改签、散客班次）、
  `loss`（证据损失、延迟损失、改签、散客班次与 `total_loss`）。
- `alternative_loss`（= `other_route_loss` / `loss_of_other_route`）：**未选路线的另一方损失**，
  含 `key`、`tier_rate`、`early_risk`、`expected_early_groups`、`expected_early_people`、
  分项与 `total_loss` 及说明。
- `selected_cost`：所选路线自身代价（8 分钟延迟、改签、散客等待）。
- `observations`/`evidence`：按原编号回查出的原始观摩（回执号、事件号、路线、人数、档位、标签）；
  `refs`、`resolved_refs`、`missing_refs`。
- `rules[]`：分档规则、原编号回查、唯一接续三条判定留痕；`warnings` 含
  `tier_sample_below_floor`（每档仅 2 条、低于 `min_sample=3` 时）、
  `connection_rebooking_required`、`walkin_wait_next_shift`。
- 出处 `edition`、`epoch`；首次 `reused: false`，同复核号重放 `reused: true`。

复核结果在签发事务内写入 `large_group_route_review` 表并保存完整结果 JSON 与规范化输入摘要；
之后即使有更新的摊位帧或切版，重试与回读都返回签发时快照。同 `review_id` 不同输入返回
`409 large_group_review_conflict`；并发同号提交靠主键与 `IntegrityError` 回放保证只落一行。

## 汇总与性能

`summarize-large-group-observations` 对 `dispatch_receipt` LEFT JOIN `outcome` 做一次集合查询，
按 `scope`/`epoch`/可选 `tier`/`route` 过滤，返回 `total`、`labeled`、`pending`、`items`
（受 `limit`，默认 200、上限 5000）以及 `by_tier`、`by_route` 的计数与平滑率。
`dispatch_receipt(scope, epoch, party_tier)` 与 `outcome(receipt, label)` 建有索引；
200 条样本的端到端调用在本机约 10–15 ms，回归测试断言小于 1 秒。

## 运行叙事与回归

```sh
# 39 步端到端叙事：早班证据 -> 第三批旧排名仍在织篮 -> 复核改走竹编 -> 重试/回读/汇总/回查/列表
python3 -m service --db state/large-group.sqlite3 demo \
  --scenario fixtures/large-group-route-review.json

# 单独调用复核
python3 -m service --db state/large-group.sqlite3 review-large-group-route --input - <<'JSON'
{
  "review_id": "review-third-batch-12", "scope": "market-street", "at": 140,
  "party_size": 12, "original_stop": "basket-stop", "alternative_stop": "bamboo-stop",
  "lane": "lane-2", "accessible": true, "slot": 52200, "minutes_left": 90,
  "connection_at": 53100, "start_delay_seconds": 480, "rebookable": true,
  "observation_refs": ["morning-basket-small-01", "ev-basket-large-01",
                        "morning-basket-large-02", "morning-bamboo-large-01",
                        "morning-bamboo-large-02"]
}
JSON

python3 -m unittest tests.test_large_group_route_review -v
pytest -q
```

HTTP 示例见 [examples/large-group-route-review.http](../examples/large-group-route-review.http)。
