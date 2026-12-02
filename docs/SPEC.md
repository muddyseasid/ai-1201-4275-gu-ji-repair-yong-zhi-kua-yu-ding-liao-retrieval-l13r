# 古籍修复用纸跨语订料检索接口与数据契约

双语纤维术语 → 补纸物料索引与替代边 → 纤维性能边界 → 订料序列。同一查询固定读一个 SQLite 版本。配置表不变时，发布复用之前的模块版本；倒排只复制原有效切片并替换受影响的键。

## 业务请求

- `POST /api/order-stock` 接受 `query`、`scope`、`limit`、`facts` 及可选 `thread`。`query` 最长 480 个字符，结果量上限 20。样本业务字段为 `original_fiber`, `grain_requested`, `required_gsm`, `intake_at`, `min_stock_sheets`, `min_fiber_strength`, `minimum_wet_strength`。
- 同一册书的多处破损可在一次请求里通过可选 `damages` 提交（1–20 项，每项含唯一 `ref`、`sheets` 与可选 `query`、`facts`），系统出一张整册订料单。处级 `facts` 在整单 `facts` 上叠加、处级 `query` 缺省回退整单 `query`，每处沿用中外文检索并只在符合自身规格的候选里挑选，候选排序仍反映补纸与原纸的匹配程度。
- 整册分配在满足全部库存上限的前提下，按候选名次向量字典序取最优：先让拿到最差候选的一处尽量靠前，再逐处改善。因此几处争用同一批纸时，会保住一个首选而让另一处退到其自身的次选；同一纸批写进单里的总张数绝不超过其 `stock_sheets` 上限。任何一处没有可交付候选或共享库存不足，整单先缓签（`context.decision=order-stock_held`、`result` 为空并在 `volume.shortages` 登记原因），不写任何订料行；补足库存后用同一请求按现库存重查即可签发。响应在 `volume` 中给出每处候选数、指派纸批、各批库存上限、已分张数与缺纸明细。
- `POST /api/releases` 接受 `command`、`expected`、`reason`、按模块传递的 `operations`、`withdrawals` 或独立 `restore`。每项变更全量替换同键记录，`{"ref":"物料标识","delete":true}` 删除原记录。相同命令重试返回原回执；以同一标识提交不同内容返回 409。
- `GET /api/status` 返回已提交的版本号、当前模块摘要和最近 15 次发布。每条查询也记录版本、请求者和结果数量。有效期及窗口为 `[starts, ends)`，时间字段按 UTC 秒处理，样本用独立重放时钟。
- 结果信用度与候选筛选属于业务规则。主要文本通道以标题、别名和原文的命中权重结合当前可见集合的逆文档频率打分；另一条按业务字段独立召回。秩融合对每路第 r 位累加 `权重 / (常数 + r)`，同分按记录号。窗口、权限、禁用和版本条件仍能淘汰命中项。

## 发布表字段

| 模块表 | 职责 | 字段 |
|---|---|---|
| `bilingual_pulp` | 组合词条按业务域和有效期解析，再沿别名展开。 | `form`, `expansions`, `scope`, `priority` |
| `sheet_stock` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `pulp_code`, `paper_gsm`, `grain`, `paper_family`, `sheet_at`, `stock_sheets`, `paper_square`, `paper_delay`, `fiber_strength`, `secondary_pulp`, `sheet_distance`, `patch_reach`, `paper_caliper`, `wet_strength`, `absorb_time`, `wood_ash`, `grain_angle`, `long_fiber`, `sheet_fold`, `edge_distortion`, `supplier_age`, `lot_variance`, `run_yield`, `drying_span` |
| `fiber_alias_graph` | 按双语公布的纸张整理链评估在库替代 | `origin`, `target`, `cost`, `cap` |
| `paper_tolerances` | 限值校验按克重、厚度区间保留安全余量 | `low`, `high`, `margin` |
| `grain_direction` | 偏短纤及修复方向遵循纸张纤维纹理 | `offers`, `requires`, `unknown` |
| `sheet_ancestry` | 选择纸坊现行批次并保留纸号谱系记录 | `field`, `ceiling`, `tenure` |
| `conservation_order` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score` |

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
