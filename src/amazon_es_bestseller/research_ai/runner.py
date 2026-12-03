"""Run a bounded, resumable audit over the successful results of one detail run."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
import os
from pathlib import Path

from ..collection.runtime_io import atomic_json, read_json
from ..monitoring.detail_planner import validate_detail_plan, write_detail_plan
from ..qa.admission_verifier import issue_receipt, verified_fact_ledger, verify_vote
from ..qa.detail_admission import build_admission, category_key, indexed
from ..qa.research_release import fingerprint, product_asin
from .budget import AuditLedger, tokens_estimate
from .evidence import build_packet
from .prompts import messages
from .providers.base import FakeProvider, ProviderFailure
from .providers.deepseek import DeepSeekReviewProvider
from .schemas import ADMITTED, HOLD, PARTIAL, PENDING, UNCERTAIN

_SUCCESS = {"SUCCESS", "REUSED", "ALREADY_SUCCESS"}


def _config_path(root, value):
    if not isinstance(value, str) or not value:
        raise ValueError("AI_CONFIG_PATH_REQUIRED")
    return (root / value).resolve()


def _provider(config, fixtures, *, authorized, offline):
    model = config.get("model")
    if not isinstance(model, str) or not model or "/" in model:
        raise ValueError("AI_CONFIG_MODEL_REQUIRED")
    if config.get("provider") == "fake":
        return FakeProvider(model, fixtures)
    if config.get("provider") == "deepseek":
        return DeepSeekReviewProvider(model, config.get("resolved_model"),
                                      os.environ.get("DEEPSEEK_API_KEY"), authorized=authorized, offline=offline)
    raise ValueError("AI_PROVIDER_NOT_SUPPORTED")


def _rates(provider, value):
    if provider.simulated:
        return {"input_per_million_cny": 0, "output_per_million_cny": 0}
    if (not isinstance(value, dict) or value.get("model") != provider.model
            or value.get("resolved_model") != provider.resolved_model
            or not value.get("verified_at") or not value.get("verified_by")
            or value.get("reference_url") != "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"):
        raise ValueError("AI_PRICE_CARD_NOT_VERIFIED_FOR_MODEL")
    from .budget import micro_cny
    required = {"input_per_million_cny", "output_per_million_cny"}
    if required - value.keys() or not all(micro_cny(value[key]) > 0 for key in required):
        raise ValueError("AI_PRICE_CARD_RATES_REQUIRED")
    return {key: value[key] for key in required}


def _integer(cfg, key, default, lo, hi):
    value = cfg.get(key, default)
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"AI_CONFIG_RANGE:{key}")
    return value


class DetailResearchGate:
    """A run callback. It consumes snapshots already persisted by the executor."""

    @classmethod
    def from_config(cls, path, plan, *, offline, authorized):
        path = Path(path).resolve()
        cfg = read_json(path)
        if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
            raise ValueError("AI_CONFIG_REQUIRES_ENABLED")
        fixtures = read_json(_config_path(path.parent, cfg["fake_responses"])) if cfg.get("fake_responses") else {}
        if not isinstance(fixtures, dict):
            raise ValueError("AI_FAKE_FIXTURES_MAP_REQUIRED")
        primary = _provider(cfg.get("primary") or {}, fixtures, authorized=authorized, offline=offline)
        secondary = _provider(cfg.get("secondary") or {}, fixtures, authorized=authorized, offline=offline)
        if (primary.simulated != secondary.simulated
                or (primary.name, primary.resolved_model) == (secondary.name, secondary.resolved_model)):
            raise ValueError("AI_SECONDARY_MUST_USE_DISTINCT_MODEL_OR_PROVIDER_IN_SAME_MODE")
        if primary.simulated and not offline:
            raise ValueError("AI_FAKE_CLI_REQUIRES_OFFLINE_DETAIL")
        if not primary.simulated and fixtures:
            raise ValueError("AI_REAL_PROVIDER_CANNOT_USE_FAKE_FIXTURES")
        candidates = read_json(_config_path(path.parent, cfg.get("candidates")))
        full_plan = validate_detail_plan(read_json(_config_path(path.parent, cfg.get("pool_plan"))))
        return cls(
            candidates, full_plan, plan, providers=(primary, secondary),
            rates={f"{provider.name}/{provider.model}": _rates(provider, cfg.get(which, {}).get("price_card"))
                   for which, provider in (("primary", primary), ("secondary", secondary))},
            ledger_path=_config_path(path.parent, cfg.get("state_dir")) / "research_gate.sqlite",
            limit=cfg.get("budget_limit_cny", 10),
            target=_integer(cfg, "target", 5500, 1, len(candidates["records"] if isinstance(candidates, dict) else candidates)),
            window=_integer(cfg, "window", 100, 1, 5500),
            workers=_integer(cfg, "max_concurrency", 2, 1, 8),
            retries=_integer(cfg, "max_retries", 2, 0, 5),
            max_output=_integer(cfg, "max_output_tokens", 4096, 1024, 16384),
            max_input=_integer(cfg, "max_input_bytes", 100_000, 10_000, 1_000_000),
        )

    def __init__(self, candidates, full_plan, plan, *, providers, rates, ledger_path, limit,
                 target, window, workers=2, retries=2, max_output=4096, max_input=100_000):
        self.candidates = candidates.get("records") if isinstance(candidates, dict) else candidates
        self.pool = indexed(self.candidates, "ai_candidates")
        self.full_plan = validate_detail_plan(full_plan)
        full_actions = indexed(self.full_plan["records"], "ai_pool_plan")
        actual = validate_detail_plan(plan)
        planned = indexed(actual["records"], "ai_batch_plan")
        self.pool_hash = fingerprint(self.candidates)
        if not self.full_plan.get("plan_hash") or not actual.get("plan_hash"):
            raise ValueError("AI_DETAIL_REQUIRES_HASHED_PLANS")
        if set(planned) - self.pool.keys() or set(full_actions) - self.pool.keys():
            raise ValueError("AI_DETAIL_OUTSIDE_FROZEN_POOL")
        if actual.get("snapshot_id") != self.full_plan.get("snapshot_id") or any(
                {k: v for k, v in row.items() if k != "research_admission_batch"} != full_actions.get(asin)
                or row.get("research_admission_batch", self.pool_hash) != self.pool_hash for asin, row in planned.items()):
            raise ValueError("AI_DETAIL_ACTION_NOT_IN_FROZEN_PLAN")
        if any(product_asin(row.get("product_url")) != asin for asin, row in self.pool.items()):
            raise ValueError("AI_CANDIDATE_PRODUCT_URL_MISMATCH")
        for row in self.candidates:
            category_key(row)
        self.providers = providers
        self.mode = "SIMULATION" if providers[0].simulated else "AI_SOURCE_ADMISSION"
        self.target, self.window, self.workers = target, window, workers
        self.retries, self.max_output, self.max_input = retries, max_output, max_input
        self.journal = AuditLedger(ledger_path, limit, rates, scope={
            "pool_sha256": self.pool_hash, "plan_sha256": self.full_plan["plan_hash"], "target": target,
            "mode": self.mode})
        # Validate before collection and give the prior pending queue precedence.
        if len(planned) > window:
            raise ValueError("AI_DETAIL_PLAN_EXCEEDS_ACTIVE_WINDOW")
        self.planned = planned
        known = self.journal.captures()
        # A previously captured product should be re-reviewed without another
        # page request. A resumed original network action can use its checkpoint.
        from ..collection.detail_executor import NETWORK_ACTIONS
        if any(row["detail_action"] in NETWORK_ACTIONS and asin not in known for asin, row in planned.items()):
            previous = self._evaluate(known, "pre-dispatch", lookup_only=True)
            state = self._progress(known, previous, allow_network=True)
            new_network = {a for a, row in planned.items() if row["detail_action"] in NETWORK_ACTIONS and a not in known}
            if new_network - set(state["dispatch_asins"]):
                raise ValueError("AI_DETAIL_NEW_NETWORK_OUTSIDE_ACTIVE_WINDOW")

    def _vote(self, packet, provider, number, run_id, lookup_only):
        body = messages(packet, provider.model, round_number=number)
        if sum(len(m["content"].encode("utf-8")) for m in body) > self.max_input:
            return None, "AI_INPUT_LIMIT_EVIDENCE_PRESERVED"
        fixture = provider.fixtures.get(packet["asin"], {}) if provider.simulated and hasattr(provider, "fixtures") else {}
        key = fingerprint([provider.name, provider.model, provider.resolved_model, packet["packet_sha256"],
                           body, self.max_output, fixture])
        cached = False
        while True:
            status, value = self.journal.claim(key, run_id=run_id, asin=packet["asin"],
                provider=provider.name, model=provider.model, round_number=number,
                input_tokens=tokens_estimate(body), max_output=self.max_output,
                max_attempts=self.retries+1, lookup_only=lookup_only)
            if status == "CACHED":
                cached = True
                try:
                    vote = verify_vote(value, packet, model=provider.model,
                                       actual_model=provider.resolved_model, expected_model=provider.resolved_model)
                except (ValueError, TypeError, RecursionError):
                    return None, "AI_CACHED_VERIFICATION_FAILED"
                break
            if status != "RESERVED":
                return None, status
            request_id = value
            try:
                reply = provider.review(packet, body, round_number=number, max_output_tokens=self.max_output)
            except ProviderFailure as exc:
                retryable = exc.retryable and self.retries
                self.journal.settle(request_id, outcome="RETRYABLE_PROVIDER" if retryable else "FAILED_FINAL",
                                    diagnostic=str(exc))
                if retryable:
                    continue
                return None, str(exc)
            except Exception:
                # An interrupted provider may have charged the request. Keep
                # the full reservation charged, and never log secrets.
                self.journal.settle(request_id, outcome="FAILED_FINAL", diagnostic="AI_PROVIDER_UNEXPECTED_FAILURE")
                return None, "AI_PROVIDER_UNEXPECTED_FAILURE"
            try:
                vote = verify_vote(reply.text, packet, model=provider.model,
                                   actual_model=reply.resolved_model, expected_model=provider.resolved_model)
            except (ValueError, TypeError, RecursionError) as exc:
                code = str(exc).split(":", 1)[0]
                retryable = self.retries and (code.startswith("AI_RESPONSE") or not reply.text.strip())
                self.journal.settle(request_id, reply=reply,
                                    outcome="RETRYABLE_RESPONSE" if retryable else "FAILED_FINAL",
                                    diagnostic=f"VERIFICATION_FAILED:{code}")
                if retryable:
                    continue
                return None, f"VERIFICATION_FAILED:{code}"
            if self.journal.settle(request_id, reply=reply, outcome="VERIFIED", verified=reply.text) != "VERIFIED":
                return None, "AI_USAGE_EXCEEDED_RESERVATION"
            break
        return {"provider": provider.name, "model": provider.model,
                "resolved_model": provider.resolved_model, "round": number, "cache_hit": cached,
                "vote": vote, "facts": verified_fact_ledger(vote, packet)}, ""

    def _review_one(self, item, run_id, lookup_only):
        asin, (product, evidence) = item
        try:
            packet = build_packet(asin, product, evidence, self.pool[asin])
        except (ValueError, TypeError, KeyError, OSError, UnicodeError) as exc:
            return {"status": PENDING, "error": str(exc), "stage": "EVIDENCE_REVIEW"}
        output = {"status": PENDING, "packet": packet, "votes": []}
        primary, reason = self._vote(packet, self.providers[0], 1, run_id, lookup_only)
        if packet["parser_gaps"]:
            output["stage"] = "PARSER_MISSED"
        if primary is None:
            output["error"] = reason
            if reason == "AI_INPUT_LIMIT_EVIDENCE_PRESERVED":
                output["stage"] = "EVIDENCE_REVIEW"
            return output
        output["votes"].append(primary)
        if packet["parser_gaps"]:
            output["error"] = "AI_PARSER_MISSED"
            return output
        if primary["vote"]["decision"] in {HOLD, UNCERTAIN}:
            second, reason = self._vote(packet, self.providers[1], 2, run_id, lookup_only)
            if second is None:
                output["error"] = reason
                output["second_review_required"] = True
                return output
            output["votes"].append(second)
        try:
            receipt = issue_receipt(packet, self.pool[asin], evidence, output["votes"], self.mode)
        except (ValueError, OSError) as exc:
            return {**output, "error": str(exc), "stage": "EVIDENCE_REVIEW"}
        return {**output, "status": receipt.decision, "receipt": receipt,
                "second_review_required": receipt.decision == UNCERTAIN}

    def _evaluate(self, captures, run_id, *, lookup_only):
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            def work(item):
                only = lookup_only if isinstance(lookup_only, bool) else item[0] not in lookup_only
                return self._review_one(item, run_id, only)
            results = {}
            completed = 0
            for asin, review in zip(captures, pool.map(work, captures.items()), strict=True):
                results[asin] = review
                if isinstance(lookup_only, set) and asin in lookup_only:
                    completed += 1
                    if completed % 25 == 0 or completed == len(lookup_only):
                        print(f"西语证据审核进度 {completed}/{len(lookup_only)}", flush=True)
            return results

    def _progress(self, captures, reviews, allow_network):
        return build_admission(self.candidates, [product for product, _ in captures.values()],
            [{"asin": a, **e} for a, (_, e) in captures.items() if e], {},
            target=self.target, window=self.window, plan_rows=self.full_plan["records"],
            allow_network=allow_network, ai_reviews=reviews, ai_mode=self.mode)

    def __call__(self, manifest, products, run_root):
        root = Path(run_root) / "research_gate"
        root.mkdir(parents=True, exist_ok=False)
        current = {}
        run_id = manifest["run_id"]
        for row in manifest["records"]:
            asin = row["ranking_asin"]
            if row["status"].upper() in _SUCCESS:
                evidence = row.get("research_capture") or None
                current[asin] = (products[asin], evidence)
        self.journal.save_captures(current)
        captures = self.journal.captures()
        active = set(current)
        # Only current successes invoke models. Old results are re-bound to
        # saved evidence for cumulative quota calculations via the cache.
        reviews = self._evaluate(captures, run_id, lookup_only=active)
        progress = self._progress(captures, reviews, not manifest["access_stop"])
        selected = progress["admitted_products"]
        atomic_json(root/"cumulative_admitted_products.json", selected)
        if progress["complete"]:
            filename = ("simulation_translation_ready_products.json" if self.mode == "SIMULATION"
                        else "translation_ready_products.json")
            atomic_json(root/filename, selected)
        atomic_json(root/"release_progress.json", {
            **{key: value for key, value in progress.items() if key != "admitted_products"},
            "stage": "SPANISH_ADMISSION", "mode": self.mode})
        dispatch = progress["dispatch_asins"]
        if dispatch:
            plan_index = indexed(self.full_plan["records"], "ai_pool_plan")
            next_rows = [{**plan_index[a], "research_admission_batch": self.pool_hash} for a in dispatch]
            write_detail_plan({"snapshot_id": self.full_plan.get("snapshot_id"), "records": next_rows,
                               "summary": {"research_admission_batch": self.pool_hash, "total": len(next_rows)}},
                              root/"next_detail_plan")
        _write_batch(root, manifest, reviews, progress, self.journal.report(run_id), self.mode)
        return str(root/"gate_report.json")


def _jsonl(path, rows):
    from ..collection.runtime_io import atomic_text
    atomic_text(path, "".join(json.dumps(r, ensure_ascii=False, allow_nan=False)+"\n" for r in rows))


def _write_batch(root, manifest, reviews, progress, budget, mode):
    records, receipts, approved, withheld, packets, facts = [], [], [], [], [], []
    pending, parser, evidence, second = [], [], [], []
    cumulative = {row["asin"]: row for row in progress["records"]}
    for execution in manifest["records"]:
        asin = execution["ranking_asin"]
        success = execution["status"].upper() in _SUCCESS
        review = reviews.get(asin, {}) if success else {}
        receipt = review.get("receipt")
        packet = review.get("packet") or {}
        error = review.get("error", "")
        if receipt and cumulative[asin]["status"] != receipt.decision:
            error, receipt = "VERIFICATION_FAILED:AI_RECEIPT_REBIND_FAILED", None
        row = {"asin": asin, "action": execution["action"], "extraction_status": execution["status"],
               "status": receipt.decision if receipt else PENDING, "reason": error or
               (receipt.reason if receipt else execution.get("error") or "DETAIL_NOT_SUCCESSFUL"),
               "html_sha256": packet.get("html_sha256"), "packet_sha256": packet.get("packet_sha256"),
               "verification_failed": error.startswith(("VERIFICATION_FAILED", "AI_CACHED_VERIFICATION_FAILED")),
               "cache_hits": sum(v["cache_hit"] for v in review.get("votes", []))}
        records.append(row)
        if packet:
            packets.append(packet)
        for vote in review.get("votes", []):
            facts.extend({**fact, "round": vote["round"], "model": vote["model"],
                          "packet_sha256": packet.get("packet_sha256"), "authority": mode}
                         for fact in vote["facts"])
        if receipt:
            payload = asdict(receipt)
            payload.pop("accepted_product")
            receipts.append(payload)
            if receipt.decision in ADMITTED:
                approved.append(receipt.accepted_product)
            if receipt.decision in {PARTIAL, HOLD, UNCERTAIN}:
                withheld.append({**row, "withheld_originals": receipt.withheld_originals})
        elif review.get("votes"):
            receipts.append({"asin": asin, "decision": PENDING, "votes": review["votes"],
                             "provider_mode": mode, "reason": row["reason"],
                             "packet_sha256": packet.get("packet_sha256")})
        if row["status"] == PENDING:
            pending.append(row)
        if review.get("stage") == "PARSER_MISSED":
            parser.append({**row, "gaps": packet["parser_gaps"]})
        if review.get("stage") == "EVIDENCE_REVIEW" or row["verification_failed"]:
            evidence.append(row)
        if review.get("second_review_required"):
            second.append(row)

    for name, rows in (("gate_records", records), ("ai_receipts", receipts), ("evidence_packets", packets),
                       ("product_facts", facts)):
        _jsonl(root/f"{name}.jsonl", rows)
    for name, rows in (("admitted_products", approved), ("withheld_products", withheld),
                       ("ai_pending", pending), ("parser_repair_queue", parser),
                       ("evidence_review_queue", evidence), ("second_review_queue", second),
                       ("budget_ledger", budget)):
        atomic_json(root/f"{name}.json", rows)
    statuses = Counter(row["status"] for row in records)
    extracted = sum(r["extraction_status"].upper() in _SUCCESS for r in records)
    atomic_json(root/"gate_report.json", {
        "run_id": manifest["run_id"], "mode": mode, "stage": "SPANISH_ADMISSION",
        "planned_count": len(records), "extracted_success": extracted, "extraction_failed": len(records)-extracted,
        "reused_count": sum(r["extraction_status"].upper() in {"REUSED", "ALREADY_SUCCESS"} for r in records),
        "reparsed_count": sum(r["action"] == "REPARSE_SAVED_HTML" and r["extraction_status"].upper() == "SUCCESS" for r in records),
        **{key: statuses[key] for key in ("AI_PASS", PARTIAL, HOLD, UNCERTAIN, PENDING)},
        "verification_failed": sum(r["verification_failed"] for r in records), "parser_missed": len(parser),
        "batch_admitted": len(approved), "admitted_total": progress["admitted"], "remaining_gap": progress["shortfall"],
        "target": progress["target"], "estimated_cost": budget["estimated_cost"], "actual_cost": budget["actual_cost"],
        "requests": len(budget["requests"]), "cache_hits": sum(r["cache_hits"] for r in records),
        "access_stop": manifest["access_stop"], "formal_source_authority": mode != "SIMULATION",
    })
