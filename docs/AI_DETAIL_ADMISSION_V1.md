# Amazon.es 西语详情自动准入 V1

状态为独立开发分支。Fake 路径用于离线验收。真实模型响应、长页面处理政策及生产接入需要另做验收。

## 执行入口

`detail-run` 已有冻结计划、访问控制、DetailState 和检查点。添加 `--ai-review-config` 后，执行器在已落盘的批次清单上触发西语审计。只对本批成功、缓存复用和重解析 ASIN 调模型。历史审核中已缓存的原始 JSON 回执会基于绑定证据复验，用于累计配额。访问停止时保留原访问结果，并对停止前已提交的成功详情运行审核。生成的后续计划在访问停止时只包含离线动作。

```powershell
python scripts/amazon_es.py --offline detail-run --plan batch/detail_plan.json --out-dir batch/run --ai-review-config batch/ai-review.json
```

最小配置示例。路径相对配置文件。小批次需显式填写目标。无 `fake_responses` 时 Fake 给出待核意见，适合检查接线和失败路径。带夹具的 Fake 始终标记 `SIMULATION`，生成 `simulation_translation_ready_products.json`，正式源签核及翻译入口会挡住该数据。

```json
{
  "enabled": true,
  "primary": {"provider": "fake", "model": "fake-a"},
  "secondary": {"provider": "fake", "model": "fake-b"},
  "candidates": "candidates.json",
  "pool_plan": "pool/detail_plan.json",
  "state_dir": "admission-state",
  "fake_responses": "synthetic-votes.json",
  "target": 5500,
  "window": 100,
  "max_concurrency": 2,
  "max_retries": 2,
  "max_input_bytes": 100000,
  "max_output_tokens": 4096,
  "budget_limit_cny": 10
}
```

当前批次计划是完整已审核计划的带哈希切片。下一轮继续使用同一候选池、完整计划和状态目录。冻结目标用前 N 条确定所有类目配额。确认整条暂缓才释放候选位置。满足配额后输出西语派生数据，中文语义及 Excel 发布仍沿用仓库各自门禁。

## 数据与验证

- Evidence Packet 保存 ASIN、请求及最终 URL、捕获时间、保存页 SHA-256、身份与选款、原始商品快照和哈希、六字段、动态规格、页面证据清单和解析／规则版本。每区块有 Evidence ID、DOM ID、DOM 顺序、原文、归属和可见性。归属包括当前子体、父体、其他变体、推荐、对照、品牌和未知。快速预览与没有子体归属的 A+ 默认保留为未知。归档未修改。配置限长以上的包仍完整落盘并进入证据队列，等待另行分段方案。
- Product Fact 含事实 ID、ASIN、对象、类型、值、单位、字段、引用、来源语种、适用变体、作用范围、关键性和状态。计数区分销售套数、包装数、每包装件数、总数和计价单位。真实来源语种标注 ES、EN、MIXED 或 UNKNOWN。默认西语翻译批次拦住需要分语种处理的派生记录。
- AI Receipt 是执行进程在校验证据后生成的结构，带版本、ASIN、候选／原始记录／HTML／Evidence Packet 指纹、Provider 模式、盲审轮次、模型及可定位事实。模型回复以 JSON Schema 严格校验。任何引用都需按对应区块找到精确原文，程序记录统一空白文本的字符范围。规则命中的关键冲突仍需解决。落盘 JSON 是追溯产物，后续累计准入通过 SQLite 已验证响应重放，并重新核实 HTML。
- `AI_PASS` 及合规 `AI_PARTIAL` 计入西语准入。局部保留仅隔离能够独立撤下的非关键 A+，原值写进回执，派生记录移除所有相关别名。暂缓候选经过独立模型复核。证据不足、两轮分歧、预算不够和验证失败分别保留原因。浏览器访问状态、ASIN 与实际文件指纹由原有程序门槛控制。

## 缓存和预算

- 缓存键覆盖 ASIN、保存页 SHA-256、原始记录、Evidence Packet、解析／规则代码指纹、提示词和 Schema、模型及实际配置版本、轮次及请求内容。相同归档且只有 DetailState 的回放时间变化时，保留首次冻结的原始审核副本。其他字段变化重算。
- 独立 SQLite 以事务预留本次 Token 估算的人民币费用，只允许在经审查的价格卡和 10 元硬上限内申请。实际用量未知时计满预留。若实测费用超预留，记录实际支出并停止新调用，等待对账。中途崩溃的未结算尝试仍占预算且同键拒绝再次调用。重试独立计费。二审记录提供独立模型、Token 及费用。
- 开发和 CI 使用 Fake。真实调用适配器按官方文档构造 DeepSeek JSON 请求，不借用翻译 Provider。未来试验需价格卡绑定实际模型、版本、来源、验证者和时间，提供 `DEEPSEEK_API_KEY`，并在经授权的非离线审核配置显式传入 `--ai-authorize-paid`。真实模型响应版本和非思考输出需实测。 [DeepSeek 人民币价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)

## 结果与恢复

批次输出在 `detail_runs/<RUN_ID>/research_gate/`。读取 `gate_report.json` 确认本批产物已写完。

- `gate_records.jsonl` 覆盖计划中的每个唯一 ASIN，包括未成功提取。 `evidence_packets.jsonl`、`product_facts.jsonl` 和 `ai_receipts.jsonl` 保存审计证据、事实和回执。
- `admitted_products.json`、`withheld_products.json`、`ai_pending.json` 和修复、证据、二审队列供分流。累计配额进度由 `release_progress.json` 提供。
- `budget_ledger.json` 有每次请求及预算。重新执行同一冻结计划时，已验证的原始响应会绑定当前归档复验，SQLite 中正在预留或用量未知的记录按照保守策略处理。生产采集的 Access Gate 和访问停止处理继续遵循执行入口。
- 尚未完成的审核不会被计作已确认剔除。真实输入启动前先用临时根目录检查完整路径和各阶段结果，确认本次使用的账本是同一个授权试验的预算账本。

## 固定案例

仓库原有 fixture 保留实际历史样本及指纹。新增测试使用明确标注的合成 HTML，覆盖错误身份和哈希、角色归属、7 g／20 g、3 件／6 件、牛源／海洋胶原、同型号不同功率、甲油限制、可并存的包装计数、真实英文语种、非关键 A+ 隔离、供应商故障、预算跨进程及访问停止后的部分进度。历史问题索引包括 B0F84KKVBS、B0G6L8QJTB、B09W98VH6S、B06XR48KP8、B0CLP3WZM3、B0HNNKZFLD、B0D4VV1867、B076JBFR3Y 和 B00G7G4EPI。可使用已有归档做后续对照，合成结果不会提升为真实语义准确率。
