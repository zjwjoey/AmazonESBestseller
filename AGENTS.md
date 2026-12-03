# AmazonESBestseller — Agent Development Rules

Last updated: 2026-08-26

## 1. Purpose

This file defines permanent development rules for AI coding agents working on `AmazonESBestseller`.

Read this file before modifying code. This repository already contains a working Amazon.es bestseller collection workflow and real collected output. Do not treat the project as greenfield.

Primary principle:

> Preserve verified working behavior first, then improve it incrementally.

## 2. Project goal

The project collects publicly visible Amazon.es Best Sellers and product-detail information for internal product-selection research.

Long-term target:

- major Amazon.es physical-product categories;
- approximately 6,000–10,000 unique ASINs;
- ranking records with source context;
- full product-detail evidence;
- Spanish/Chinese business output;
- repeatable QA.

## 3. Data Layer and Display Layer are different

This project MUST distinguish:

```text
Amazon source
    ↓
Data Layer
    ↓
Normalization / Translation / QA
    ↓
Display Layer
```

### Data Layer

Goal:

> Preserve as much publicly visible product-detail evidence as possible without losing fields.

The product-detail collector must NOT depend on a fixed specification whitelist. If Amazon exposes a new visible Key/Value attribute that is not yet recognized, preserve it as raw data.

Recommended raw attribute shape:

```text
section
label_raw
value_raw
position
source
```

The data layer may contain Product Overview, Technical Details, Additional Information, selected variation, feature bullets, product description, A+ text where collected, BSR, date first available and other visible Key/Value attributes.

### Display Layer

Goal:

> Let the user understand one SKU quickly.

The default Excel display layer uses a fixed business schema. Do not confuse display fields with the full raw data model.

## 4. Full product-detail extraction rule

The collector should preserve all useful publicly visible detail fields dynamically.

Do NOT design detail collection as only capacity, dimensions, weight, material, power and voltage.

Instead:

```text
Amazon detail page
    ↓
lossless detail collection
    ↓
raw detail store
    ↓
normalization
    ↓
translation
    ↓
display summaries
```

Unknown attributes should remain available in raw form.

## 5. Specification is a derived field

`核心规格` / `specification` is NOT the complete product detail. It is a compact summary derived from the full detail data.

Preferred evidence priority:

1. selected variation;
2. exact product title;
3. explicit package description;
4. reliable detail fields;
5. generic technical fields.

Do not allow generic values such as `quantity=1` to override explicit title/variant evidence.

## 6. Full product details and feature bullets are different

Do not merge these concepts.

Complete product details are structured facts such as material, dimensions, capacity, weight, model, color, package count, voltage, power, compatibility, country of origin, certifications and other visible Key/Value fields.

Feature bullets are Amazon `Acerca de este producto` / About this item bullet content.

## 7. ASIN is the primary product identity

Canonical product identity: `ASIN`.

ASIN must be preserved across ranking collection, detail enrichment, deduplication, translation, image handling, Excel export and future historical tracking.

Never use title, rank, row number or image URL as a replacement for ASIN identity.

## 8. Parent ASIN

`parent_asin` identifies a confirmed variation family where available. Preserve when confirmed, do not infer, child ASIN remains the product identity, and null is valid.

## 9. Ranking records and product records are different

A ranking record represents one ASIN appearing in one Amazon ranking context. Same ASIN may have multiple ranking records. Do not deduplicate ranking records by ASIN alone.

A product record represents one ASIN and its product information. Product table should normally have one row per ASIN.

## 10. Bestseller rank and Detail BSR must never be mixed

`bestseller_rank` comes from Amazon Best Sellers ranking pages.

`detail_bsr` comes from Amazon product detail pages.

Never populate bestseller rank from Detail BSR and never fabricate BSR from ranking-page position.

## 11. Category hierarchy

Use Amazon evidence such as Best Sellers category navigation, breadcrumb, Browse Node, ranking source URL and structured page data.

Canonical concepts:

```text
category_l1
category_l2
category_l3
leaf_category
browse_node_id
```

Do not invent hierarchy or duplicate one category into deeper levels merely to fill cells.

## 12. Price definitions

`current_price` is only the current price explicitly displayed by Amazon.

`original_price` is only a clearly displayed struck-through/list price.

`discount_rate` is calculated only when both current and original price are valid.

Do not reconstruct missing prices. Coupons, Prime discounts and promotional text must not silently change canonical current price.

## 13. Monthly bought

Preserve `monthly_bought_raw` and `monthly_bought_min`. The parsed value is a lower bound, not exact monthly sales.

Never infer monthly bought from ratings, reviews or rank.

## 14. Preserve raw evidence

Important transformations should preserve raw + normalized + business presentation.

Examples:

```text
title_es_raw → title_zh
date_first_available_raw → date_first_available
detail_attributes_raw → product_details_zh
```

Chinese output must never overwrite Spanish/raw evidence.

## 15. Brand rules

Brand must come from reliable evidence such as Amazon byline, explicit brand field, structured detail or reliable manufacturer/brand data.

Forbidden generic fallback: first word of title.

Missing brand is better than false brand.

## 16. Chinese product-name rules

Preferred format:

```text
核心商品类型 + 关键规格/数量 + 必要兼容型号
```

Product-type correctness has higher priority than fluent wording.

Known historical error classes that must not regress include thermal lunch bag → lunch box, reusable container → disposable container, cleaning tablets → portafilter, mini chainsaw → chain lubricant, trimmer line → trimmer machine and portafilter → tamper.

## 17. Specification QA principles

Type-check units.

Dimensions: `mm / cm / m`

Capacity: `ml / L`

Weight: `g / kg`

Known regression cases include `9L → 25.4L`, `30L → 20L`, `10×15cm → 10×10mm`.

## 18. Image rules

Image association must be traceable by product identity.

Preferred flow:

```text
ASIN → image_url → local/original image → Excel row
```

When original quality is required, do not recompress. Display resizing is allowed.

## 19. Default Excel Export Contract

When the user requests Excel export and does not explicitly provide another schema, agents MUST use the frozen project export contract.

Default workbook sheet order:

1. `类目规划`
2. `西班牙语选品清单`
3. `中文选品清单`

Do not silently add, remove, rename or reorder core columns unless the user explicitly requests a schema change.

## 20. Default Chinese export fields

The canonical order is:

```text
01 图片
02 序号
03 ASIN
04 Parent ASIN
05 商品名称（中文）
06 品牌
07 当前售价
08 划线原价
09 折扣率
10 评分
11 评论数
12 月购买量
13 一级类目
14 二级类目
15 三级类目
16 细分类目
17 畅销榜排名
18 当前选中规格 / 变体
19 核心规格（中文）
20 完整商品详情（中文）
21 商品卖点（中文）
22 首次上架日期
23 卖家
24 商品链接
25 图片链接
26 备注
```

There is no default `配送方式` field.

The previous separate fields `选品状态` and `研究备注` are replaced by one human field: `备注`.

## 21. Human notes must never be overwritten

`备注` is human-owned business data. On re-collection, re-translation, QA or re-export, preserve existing notes by ASIN. Do not clear or replace them automatically.

## 22. Exporter responsibility

The Excel exporter should primarily format already processed data. It must not become the main place where the program guesses brand, guesses categories, invents rank, identifies product type or repairs ASIN mismatches.

## 23. Parser changes require regression tests

Whenever a real parser/translation bug is fixed: reproduce it with a fixture, write a failing test, fix the implementation, verify the test passes, and keep the fixture.

Prefer saved offline fixtures over repeated live Amazon access.

## 24. Amazon access safety

Keep access conservative. On 403, 429, Robot Check, CAPTCHA, access denied or challenge pages, record the condition and stop according to current access policy.

Do not add CAPTCHA bypass, proxy rotation, cookie rotation, account rotation or stealth bypass systems by default.

## 25. Final rules

When choosing between complete but uncertain and incomplete but correct, choose incomplete but correct.

When choosing between full raw detail preservation and dropping unfamiliar fields, preserve the raw detail.

When choosing between a large refactor and a small verified change, choose the small verified change.

## 26. Closure upgrade (2026-08-27)

- The 150 Hogar + 50 DIY quota is a global-unique-ASIN contract. Selection
  must fail with `QUOTA_UNIQUE_SHORTFALL` instead of emitting a short batch.
- Detail records carry the centralized `CURRENT_DETAIL_SCHEMA_VERSION` marker;
  old records are offline-reparsed from saved HTML before any new request.
- Translation caches are keyed by ASIN plus source hash and schema version.
  Field-level `partial` status is not equivalent to full success, and raw
  Spanish evidence is immutable.
- Export runs field-closure audit and blocks P0/P1 parser, mapping, derived or
  translation-incomplete findings unless `--force` is explicit.

## 26. Field Closure Audit

Field Closure Audit is a formal QA capability for automatic fields in the frozen
Chinese 26-column contract. Trace every field as `Amazon Source → RAW → Canonical →
Derived → Display / Excel`, and classify an empty value as `SOURCE_MISSING`,
`PARSER_MISSED`, `MAPPING_MISSED` or `DERIVED_MISSING`. An empty source is valid and
must not be filled by guessing. Preserve raw evidence, keep `备注` human-owned, and
never use Detail BSR as a fallback for `bestseller_rank`.

## 27. Category-scale collection phase (2026-09-16)

The project may run controlled collection tasks across approved Amazon.es
physical-product categories. There is **no permanent global 4,500-SKU limit**:
any per-task category targets or quotas must come from the reviewed task
configuration and must not be treated as a repository-wide ceiling. Live
ranking/detail collection is allowed for an approved task, subject to the
safety controls below.

Collection rules for this controlled phase:

- Collect **one category at a time, serially**. Do not use concurrent category
  or detail collection. A task may define its own reviewed per-category target.
- For category/detail collection outside the PAGE snapshot path, keep the inter-category cooldown enabled. The plan/configuration is the
  source of the effective interval; the normal default is **1,800 seconds
  (30 minutes)**. The process must remain alive during the countdown and resume
  a persisted deadline after restart. A zero interval requires explicit task
  authorization and must not be assumed globally.
- PAGE candidate snapshots no longer wait between categories (user instruction,
  2026-10-30). Keep categories grouped and retain the shared request pacing,
  access stops, budgets, fixed worker claims and checkpoint contracts. Preserve
  historical sealed plans/clocks and legacy cooldown fields as evidence;
  never rewrite them to remove a wait. This exception applies to the serial
  CurrentPageSnapshotRunner and three-fixed-window PAGE ledger only.
- Keep normal conservative per-request pacing and the existing serial scheduler;
  do not run categories or detail requests concurrently.
- On any **Challenge, HTTP 403, HTTP 429, Robot Check, CAPTCHA, access denied or
  equivalent access-restriction signal**, immediately stop live collection,
  preserve the current evidence/state, and wait for explicit human handling or
  approval before resuming.
- Do not add or use **proxy rotation, CAPTCHA bypass/solving, stealth bypass,
  cookie rotation, account rotation, IP rotation or other access-control
  circumvention**.
- Preserve the existing Access Gate, saved-HTML evidence, checkpoint/resume
  behavior, translation-cache hash semantics, QA/Field Closure export gate, raw
  evidence, and the frozen 3-sheet / 26-column export contract.
- Resume from previously validated saved HTML/checkpoints where possible rather
  than re-requesting already completed ASINs.
- If a reviewed task declares a per-category unique-ASIN quota and the category
  cannot reach it from valid configured sources, report
  `QUOTA_UNIQUE_SHORTFALL`; do not silently fill the deficit with duplicates or
  products from another category.
- CI and default tests must remain offline and must not require Amazon
  credentials, DeepSeek credentials or a local browser profile.

This authorization applies to the currently reviewed, bounded category-scale
collection task and its configured targets. It does not authorize unrestricted
crawling, concurrent scraping, access-control bypass, a new database
architecture, or an unrequested Excel-schema change.

## 28. Reviewed 5,000-SKU scheduler authorization (2026-10-01)

For the explicitly reviewed `amazon_es_bestseller_5000_202610` task only, the
main scheduler may run up to **three research categories in parallel**. Each
category remains serial internally: its source pages and detail requests are
not concurrent with one another. The scheduler must use separate pages or
contexts with conservative request pacing, preserve the shared Access Gate,
and stop all new work when any worker observes a challenge, 403, 429, Robot
Check, CAPTCHA or access-denied signal. It must not use proxy rotation, cookie
rotation, account rotation, IP rotation or stealth bypass.

After a category finishes, its worker slot observes the reviewed
`cooldown_after_category_seconds` (normally 600 seconds for this task) before
claiming another category. The existing one-category serial scheduler remains
the approved fallback and uses its own reviewed cooldown (normally 1,800
seconds). Both modes share the same plan, evidence, ASIN registry,
checkpoint/resume state and completion Gate; switching modes must not repeat
validated source pages or details.

The parallel authorization does not apply to other tasks, does not permit
parallel detail requests outside this bounded task, and does not relax the
requirement for an approved current Bestseller category-tree snapshot and a
reviewed source plan before live collection.

An executable plan must carry `discovery_required=false`,
`sources_reviewed=true`, and an existing `source_snapshot` evidence file.
When the reviewed rank window extends beyond rank 50, the plan must request
at least two pages per source (normally `pages_per_url=2`) so ranks 51--80 are
not silently omitted. A category with pending detail ASINs is not complete;
its retry queue must be persisted and the final manifest must remain blocked
until the selected ASINs have detail evidence.

Reviewed source mappings may separate `primary` and same-category `reserve`
URLs. Reserve sources are activated only when the category lacks its unique
quota or the source spread required by the per-source cap; a global quota
shortfall persists the run so the next resume can activate unused reserve URLs.

When reparsing multiple saved-HTML directories, deduplicate by ASIN and preserve
the first valid record in the supplied directory order. CLI translation summaries
must report partial results separately from failures.

## 30. Main Consolidation V1 module boundaries

- Keep `detail-plan` → `detail-run` as the formal detail collection entry and
  preserve its Access Gate, saved evidence and checkpoint contracts.
- Keep the staged `translation-production` adapter under the existing
  `amazon-es` CLI. Its default provider is offline `fake`; a Qwen run requires
  explicit provider selection, available credentials, a valid verified price
  card, budget admission and `--yes`. `--offline` must block Qwen translation.
- Translation input, shards and release candidates are separate hash-bound
  artifacts. Do not write translated values back to collection Master data.
- Production Translation and Pre-Clean must share the canonical
  `PRODUCTION_FIELD_ALIASES` contract; raw Spanish source values take priority
  according to that ordered contract. Parsed star ratings outside `0..5` are
  invalid/missing, not clamped to a valid value.
- Do not copy Detail5500/highspeed/multisource execution stacks into the formal
  path without independent compatibility and safety evidence. Source Audit
  adapters must consume immutable copies or saved evidence, not active run state.
- Consolidation documentation must distinguish implemented, integrated,
  offline-tested, merged-to-main and production-accepted status.

## 31. Candidate snapshot and detail handoff (2026-10-20)

- `candidate-snapshot` is an offline saved-HTML replay command. Require source
  URL family checks and SHA-256 verification; keep the source page evidence and
  each source observation.
- A candidate group ID is a normalized-link grouping key, not an ASIN or a
  confirmed buyable SKU. Preserve candidate observation IDs independently.
- Candidate ASIN observations remain hints until the existing Ranking Identity
  authority gate confirms product identity. Do not pass an unverified candidate
  snapshot directly to `detail-plan`.
- Detail plans remain ASIN-keyed. Candidate IDs carried from authoritative
  ranking rows are provenance only and must not change identity, deduplication,
  or canonical product state.
- Candidate snapshots must not claim source completeness or `READY` status
  unless a separate evidence review proves the relevant authority gates.

## 32. User-reviewed browser access-stop scope (2026-10-22)

- For already approved parallel `task-collect` tasks, the latest user instruction
  replaces the all-worker stop requirement in sections 27/28 with a per-worker
  stop by default (`scheduler.access_stop_scope="worker"`). An explicit `all`
  setting retains the shared stop. This does not authorize new parallel tasks
  or raise concurrency, quotas, request rates or source budgets.
- Stop the restricted browser, reserve its outstanding ASIN claims, preserve
  evidence/checkpoints, and disable its slot for the remainder of the run.
  Other normal browsers may continue their original planned work. Never replace
  a restricted browser or transfer its blocked work to another browser.
- A stopped run requires explicit human handling and `--resume-access-stopped`
  before restart. Partial progress must not pass the final completion gate.
- Delivery checks use the normal postal-code UI to correct non-Spain/unknown
  destinations and verify Spain before continuing. Repeated checks must inspect
  the current page instead of blindly trusting a prior successful session check.
- Keep the access detector and historical challenge-cache stop unchanged.
  No proxy/profile/account/cookie/IP rotation or challenge bypass is authorized.

## 33. Snapshot expansion and offline evidence (2026-10-28)

- New PAGE tasks may use explicit 10k/20k/50k profiles. Never reinterpret or edit
  an existing sealed plan/clock to change its target. Profile preparation is not
  LIVE approval; source budgets, identity and access gates remain mandatory.
- `CARD_IMAGE_V1` and `SPAIN_UI_PREFLIGHT_V1` are opt-in, approval-bound contracts.
  Old evidence replays with its original field contract. Image URLs come from
  the same product card/link, never another card, guessed variant or title.
- Read-only tools must query an isolated DB+WAL copy. SQLite `mode=ro` alone
  can update the original `-shm`; do not open protected source databases even
  for status/benchmark. Reject a copy if source metadata changes during capture.
- Incremental counters are derived progress only. Confirm source-quota skips
  and total-target stops against the full projection; final DOM/receipt and
  CSV/JSONL reviews remain mandatory. Destination-reviewed runs retain the
  original projection path. Do not manufacture missing historical approvals.
- Cooperative pause does not reset budgets/deadlines or release access stops.
  Raw observations, ASIN hints, manual notes and detail handoff authority are
  unchanged. See `docs/SNAPSHOT_MODULE_50000.md` for implementation boundaries.

## 34. User-reviewed PAGE fault handling (2026-10-29)

- The reviewed three-fixed-window PAGE path may use `access_stop_scope="worker"`
  with an explicitly reviewed `fault_handling_contract="PAUSE_ALERT_V1"` amendment.
  Existing sealed `all` amendments keep their original scope. Do not rewrite old
  plans, approvals, clocks, deadlines, budgets or evidence to adopt this policy.
- A page-open/body/DOM failure disables that fixed worker, preserves its ambiguous
  claims and alerts the user. Other healthy workers may continue their original
  admitted same-category work. Never retry, replace or transfer the failed claim.
- A shared journal, queue, identity binding or commit/review failure stops all new
  requests. Keep the owner process/context alive in `WAITING_FOR_OPERATOR`, save
  the original exception and show a desktop notice. Acknowledging a notice never
  releases access stops, renews a clock or resumes collection.
- Recovery and LIVE execution still require reviewed evidence, current Spain UI
  and access checks and the original task clock. Offline tests and a new local
  release do not authorize collection. See `docs/SNAPSHOT_FAULT_ALERTS.md`.

## 35. Spanish source, Chinese semantic QA, and formal research delivery (2026-12-02)

- Follow [the mandatory research release standard](docs/ES_ZH_RESEARCH_RELEASE_GATE.md)
  for batch, incremental, historical replacement, and re-export work. Record
  source admission, Chinese semantic acceptance, and workbook acceptance
  separately for each ASIN.
- Hold rows with unresolved product identity, current variation, or critical
  purchase and use facts. Preserve verified facts and restrictions during
  display cleanup. Read back the final workbook before claiming formal release.
