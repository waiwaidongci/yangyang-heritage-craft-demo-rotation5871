# 历史街区工艺示范的驻点轮转表的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`suggest-next-craft-stop` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-craft-rotation` | `edition`、`accepted` |
| 2 | `publish-craft-rotation` | `edition`、`epoch` |
| 3 | `bind-demo-host` | `generation` |
| 4 | `ingest-demonstrator-checkin` | `recorded` |
| 5 | `bind-demo-host` | `generation` |
| 6 | `ingest-demonstrator-checkin` | `recorded` |
| 7 | `suggest-next-craft-stop` | `selected`、`epoch` |
| 8 | `record-demo-transfer` | `recorded`、`item` |
| 9 | `read-feedback-summary` | 业务成功 |
| 10 | `ingest-demonstrator-checkin` | `recorded` |
| 11 | `suggest-next-craft-stop` | `selected` |
| 12 | `bind-demo-host` | HTTP 409 |
| 13 | `read-decision-receipt` | 业务成功 |
| 14 | `sample-outcomes` | 业务成功 |

## 大团路线复核叙事

```sh
python3 -m service --db state/large-group.sqlite3 demo \
  --scenario fixtures/large-group-route-review.json
```

`fixtures/large-group-route-review.json` 共 39 步，逐步核对：八个八人以下小团在织篮
（`basket-stop`）全部成功；两个十二人大团在织篮早退；隔离坏帧期间两个十二人大团改在竹编
（`bamboo-stop`）暴露，一成一败；第三批十二人在旧的全档混合排名下仍选中织篮；
`review-large-group-route` 按八人以下/十二人分档回查 12 个原编号（回执号与事件号混用），
给出唯一接续 `bamboo-stop`（`switch_alternative`），回执 `alternative_loss` 写明织篮路线
`0.667` 早退风险、约 8 名团员的另一方损失，并记录竹编晚 8 分钟、需改签、散客再等一班；
同请求重试 `reused: true` 且复核表只有一行、`outcome` 不新增；`read-large-group-review`
回读同一回执；`summarize-large-group-observations` 返回 `total=13、labeled=12`；
`lookup-large-group-observations` 按原编号回查；`list-large-group-reviews` 计数为 1。
规则与字段见[大团路线复核说明](LARGE_GROUP_ROUTE_REVIEW.md)。
