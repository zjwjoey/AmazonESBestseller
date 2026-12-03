# Amazon.es 西语准入、中文验收与正式交付硬规范

生效日期 2026-12-02。适用于 Amazon.es 研究表的首批、增量、历史 SKU 补位、离线修订和重新导出。

本规范补充 [通用 QA 规则](QA_RULES.md)、[详情审计流程](POST_DETAIL_AUDIT.md)和 [Translation V2](TRANSLATION_V2.md)。正式交付必须经过以下三道验收。规则筛查结果、翻译执行结果和语义验收结果分别记录。

## 1. 西语事实准入

1. 每条记录以所选子 ASIN 为产品主键，绑定商品链接、保存页、HTML SHA-256、所选款式和原文字段位置。只有父子关系有证据时才记录父 ASIN。父体页面、其他变体和系列内容不得充当当前款规格。
2. 逐 ASIN 检查标题、所选款式、描述、卖点、规格及 A+ 的字段覆盖和关键事实。对存在内容的字段核对商品主体、型号、关键规格、数量、单位、适用范围、否定和安全限制。规则命中、来源间不一致或证据缺失时，必须回查保存页中的具体区块，记录适用对象和结论。无法证明语义核对完成的记录保持待审。
3. 数量、尺寸、容量、重量、功率和电压必须同时保留数值、单位及对象。商品件数、套内件数、销售套数和计价单位分别解释。采用所选款式、标题或包装说明作为证据时，必须确认对应本 SKU 和待核事实。
4. 对空白沿用项目的字段闭环分类，区分源缺、漏提、映射缺失和派生缺失。只有同 ASIN 保存证据支持时才能恢复。恢复字段必须记录来源区块并重新验收。
5. A+ 只纳入有归属证据的内容。系列选项、竞品对照、评论、推荐及页面控件不能成为本款关键规格。经核实为主体或款式串项的记录必须整条暂缓。

## 2. 中文语义验收

1. 中文译文须绑定已准入的原文字段并逐 ASIN 验收。关键事实必须可回指原文，特别是型号、组件、数量、单位、兼容前提、否定及使用限制。核查完整条件，例如「可微波加热」若受「取下盖子」约束，最终译文须保留该条件。
2. 翻译完成、程序通过、缓存命中只记录对应环节的结果。中文语义验收须有字段级结论和证据。发现错译、漏译或原文写法矛盾，要分别记录原因。数值换算须保持原值可追溯，两个原文数值相矛盾时禁止静默取舍。
3. 修改译文必须以同 ASIN、同款式原文为依据，并回读变更后的字段及依赖它的标题、核心规格或摘要。西语原文和保存页证据保持只读。旧译文补位和当前批次使用同一验收标准。

## 3. 处置与正式导出

| 处置 | 条件 | 正式表处理 |
| --- | --- | --- |
| 通过 | 身份和适用的关键事实均已核对，译文及展示内容符合证据 | 纳入 |
| 局部保留 | 身份、款式和关键事实已确认，可独立隔离有争议的非关键字段 | 保留可证内容，撤下未证实说法，内部账本保留原值和原因 |
| 整条暂缓 | 商品身份或款式无法确认，或未解决的关键问题影响订购、安全使用、核心功能和适配判断 | 留在暂缓账本，排除出正式表 |
| 尚未完成 | 缺少准入或语义验收记录，或仍有关键回查未完成 | 留在待处理队列 |

1. 工作流状态和审计措辞写入内部账本。展示文本的清理不得删除事实含义、否定、限制条件或人工备注。一个句子同时含有审计提示和重要条件时，先拆分并保留条件，再移除审计提示。仅能确认凝胶甲油用途时，展示须限定在凝胶甲油范围。
2. 正式导出须回读实际 Excel。核对语义验收后的关键事实、限制条件、ASIN、链接和行序。按本批要求同时交付有图与无图版时，两版业务数据须逐格一致，图片须按 ASIN 锚定。中西语表共同收录的 SKU 须逐 ASIN 对齐。
3. 正式表只纳入通过和合规的局部保留记录。未解决的关键问题、未验收记录、ASIN 错配、关键事实或限制在导出中变动，均阻止涉及的 SKU 进入正式表。发现正式表存在上述问题时，必须隔离该输出并完成受影响范围的复核。数量不足时记录缺口，补位来源必须重新通过这三道验收。
4. 验证稿、试跑产物及未满足验收的强制输出应标注状态，并与正式交付分别列账。

## 4. 每批持续执行

- 开始前冻结输入名单和来源版本。逐 ASIN、逐字段登记原文位置、原值、译文、证据指纹、判定、处置和复核结果。保存原始证据及前后修订值。
- 仅在所选款式、字段证据及依赖的上下文仍一致，且旧结论可追溯时复用验收结果。来源、派生关系或适用规则变化时，重审受影响字段及其展示值。允许以已验证的保存页离线恢复。
- 每批独立对账。报告西语准入量、中文语义通过量、局部保留量、整条暂缓量、待处理量、历史补位量和最终导出量。按同一批 ASIN 集合核对各阶段，保留数量变化的逐条原因。
- 确认的重复性缺陷须加入离线回归。修复后用原保存页和对照样本验证漏拦与误拦，再验证最终导出。每批正式交付前跑适用回归。覆盖范围不足的检查须说明已核范围及未核范围。
- 基础回归必须覆盖 7 g／20 g 的同页差异、牛源／海洋胶原的来源差异、1 套含 4 件的合法并存，以及备注清理时保留普通指甲油的适用限制。样本应包含应暂缓和应保留的正反例。

## 5. 实施验收

先用已保存的 HTML 和确认错例做离线回归，再把原批 5,373 条与旧账本中的 1,267 条未采用记录按 ASIN 对账。对处置变化逐条确认依据，旧暂缓结论作为核对线索。通过回归和工作簿回读后，再把新增校验接入后续批次的正式流程。记录规范、实现、离线验证和生产接入的实际状态。

## 6. 仓库执行入口

从仓库运行 `scripts/amazon_es.py`，以便使用本仓库的实现。模板和检查均可离线运行。下列文件名代表各批自己的派生文件和验收目录。

```powershell
python scripts/amazon_es.py --offline research-review --products reviewed-master.json --review-dir review
python scripts/amazon_es.py --offline research-review --products reviewed-master.json --review-dir review --verify-source
python scripts/amazon_es.py --offline research-review --products reviewed-master.json --translations approved-zh.json --review-dir review
python scripts/amazon_es.py --offline export --products reviewed-master.json --translations approved-zh.json --research-review-dir review --out bilingual-release.xlsx
```

- 第一条命令生成 `source_review.template.json`。审核者在 `source_review.json` 记录通过或局部保留的 ASIN，并填写 `reviewer`、`html_path`、`html_sha256`。用模板中的 `source_binding` 绑定原文。六字段逐项保存 `decision` 和 `section`，有内容的字段还要填写 `quote`。区块使用保存页 HTML 元素 ID。已撤下的局部字段在派生输入中留空，并在 `WITHHELD` 记录中说明原因。命中规则须在 `resolved_findings` 按代码写明证据和处置。模板的初始状态是 `PENDING_REVIEW`。
- 西语签核通过后，再导入按 ASIN 对应的中文译文。第三条命令生成 `translation_review.template.json`。审核者在 `translation_review.json` 用 `translation_binding` 和 `source_review_binding` 绑定证据。六字段逐项登记判定及西语和中文锚点。按模板列出的 `restriction_clauses` 在各字段的 `restriction_pairs` 逐句登记 `source_quote` 与 `target_quote`。只有一句限制时兼容旧的 `restrictions` 格式。已可机械识别的适用对象在实际中西语导出单元格再次对照。展示含核心规格时，登记 `core_specification_quote`。对可独立省略的 A+ 辅助内容记录 `DISPLAY_OMITTED` 及原因。
- 正式导出验证两份签核记录，先保存验证文件，再从磁盘回读实际 Excel。通过后生成正式文件和 `.release_status.json`。已有正式文件须使用新输出名。旧的 `--force` 和生产适配器的 `--debug-export` 输出属于验证稿。
- 换批或离线重放后，可用 `research-review --products … --translations … --reuse-from 原签核目录 --review-dir 新目录` 复验旧签核。原目录包含 `products.json`、`translations.json`、`source_review.json` 和 `translation_review.json`。程序重新核验保存页及两份签核，只沿用商品内容和译文一致的结果。只变更批次、抓取时间或解析时间可重新绑定。`review_reuse.json` 逐 ASIN 记录仍需复核的字段。用 `reusable_products.json` 和 `reusable_translations.json` 进入正式导出验收。
- 单工作表四份交付使用下方命令验收。顺序是西语无图、西语带图、中文无图、中文带图。图片清单逐 ASIN 提供实际嵌入图片的 `sha256`。验收通过后形成绑定四份工作簿指纹的 `bundle_release_status.json`。

```powershell
python scripts/amazon_es.py --offline research-review --products reviewed-master.json --translations approved-zh.json --review-dir review --workbooks es.xlsx es-images.xlsx zh.xlsx zh-images.xlsx --image-manifest images.json
```

这套门槛也接入本仓库 `translation-production --stage export` 的正式分支。继续执行既有的生产来源、供应商来源和字段闭环 QA 检查。首版新增的自动筛查覆盖回归中的几类信号。全量语义验收须逐 ASIN 签核。

## 7. 详情提取批次按西语准入达标

选品交接后使用 `detail-admission` 离线计算进度和生成下一段 `detail-run` 计划。候选名单维持冻结顺序，前 N 条形成各 Action 一级、二级类目的目标配额。后续轮次传入上一轮账本校验范围。每轮使用新的输出目录，原计划、保存页和西语主表保留。

```powershell
python scripts/amazon_es.py --offline detail-admission --candidates handoff.json --target 5500 --window 100 --plan pool/detail_plan.json --out-dir round-001
python scripts/amazon_es.py --offline detail-admission --candidates handoff.json --target 5500 --window 100 --plan pool/detail_plan.json --previous-report round-001/detail_admission.json --run-dir detail-run-output --source-review source_review.json --out-dir round-002
```

- 三个数字分别记录 HTML 索引量、已解析量和西语已准入量。只有保存页身份、指纹和六字段签核均通过的 `PASS` 或 `PARTIAL` 才计入目标。全额达到时输出 `translation_ready_products.json`。
- `detail_admission.json` 逐 ASIN 提供 `source_request`、HTML 指纹、冲突线索和可回查的修复建议。数量核查区分销售套数、每套件数、总数，并在标题与变体可相互证实时核查正文或卖点明确写出的另一数量。字段回填先排除占位、重复及仅含元数据的候选。A+ 和待确认归属的结构化字段列入 `field_observations`，确认适用范围后才回填。查看原保存页确认漏提片段后，修订独立西语派生文件，用 `--products` 重新核对并签核。来源确实没有的字段可保持空白。
- 已落盘且尚未验收的有效候选占用本轮复核窗口。剩余窗口先派可复用保存页的任务，再派原计划中的网络动作。候选没有可执行的原计划动作时列入待排项。生成的 `next_detail_plan/detail_plan.json` 仍由原 `detail-run` 入口执行，并使用 V2 解析。联网执行沿用批准的计划和现有 Access Gate。
- 原名单候选经复核确认本批暂缓或剔除时，用 `HELD_FOR_BATCH` 或 `REJECTED` 记录 `asin`、`candidate_binding`、`reviewer` 及 `reason`。由此释放的缺口只从同一 Action 二级类目补，优先选择已核验或已有保存页的候选，账本记录被替换 ASIN。没有同类候选时留明确缺口。
- `--run-dir` 可重复提供各轮 `detail-run` 的输出目录。离线重解析沿用执行清单中的历史 HTML 路径。清单记录访问停止时，后续生成的计划仅包含离线动作。`--evidence` 接收历史索引，逐 ASIN 提供 `html_path`、`html_sha256` 和采集时保存的 `final_url`。同一 ASIN 的显式证据索引优先。历史索引缺少最终 URL 时，可以标记 `legacy_dom_identity: true`。页面 canonical、主商品输入和 `currentAsin` 一致可补证。若页面没有 `currentAsin`，须核对同名采集元数据中的正常访问、请求 ASIN、请求 URL 和最终 URL，并要求页面 canonical 与主商品输入仍一致。历史文件指纹必须匹配。
