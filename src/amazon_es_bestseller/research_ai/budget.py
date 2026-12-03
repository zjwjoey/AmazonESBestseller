"""Crash-safe audit reservations and verified response cache.

All monetary amounts are integer micro-CNY. A reservation survives an
interrupted process. Ambiguous usage is billed at least the reservation.
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
from pathlib import Path
import sqlite3
import uuid

CAP_MICRO_CNY = 10_000_000


def micro_cny(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("AI_BUDGET_PRICE_CARD_INVALID") from None
    if not number.is_finite() or not 0 <= number < Decimal("1000000"):
        raise ValueError("AI_BUDGET_PRICE_CARD_INVALID")
    return int((number * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


def tokens_estimate(messages):
    # Upper-bound charge on UTF-8 bytes plus allowance for chat framing.
    return 128 + sum(len(m["content"].encode("utf-8")) + 64 for m in messages)


def valid_tokens(value):
    return type(value) is int and value >= 0


def money(micro):
    return f"{Decimal(micro)/Decimal(1_000_000):.6f}"


class AuditLedger:
    def __init__(self, path, limit_cny, rates, *, scope):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.limit = micro_cny(limit_cny)
        self.rates = {key: (micro_cny(r["input_per_million_cny"]),
                            micro_cny(r["output_per_million_cny"])) for key, r in rates.items()}
        if self.limit > CAP_MICRO_CNY:
            raise ValueError("AI_BUDGET_LIMIT_EXCEEDS_10_CNY")
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA journal_mode=WAL")
        finally:
            db.close()
        policy = json.dumps({"scope": scope, "limit": self.limit}, sort_keys=True)
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY CHECK (id=1), cfg TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, round INTEGER NOT NULL, attempt INTEGER NOT NULL,
                asin TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, run_id TEXT NOT NULL, reserved INTEGER NOT NULL,
                estimate_in INTEGER NOT NULL, max_out INTEGER NOT NULL, rate_in INTEGER NOT NULL, rate_out INTEGER NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER,
                charge INTEGER, usage_known INTEGER, outcome TEXT NOT NULL, response TEXT, diagnostic TEXT,
                UNIQUE(cache_key, attempt))""")
            db.execute("CREATE INDEX IF NOT EXISTS ai_attempt_cache ON attempts(cache_key)")
            db.execute("CREATE TABLE IF NOT EXISTS captures (asin TEXT PRIMARY KEY, product TEXT NOT NULL, evidence TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO policy VALUES (1, ?)", (policy,))
            if db.execute("SELECT cfg FROM policy WHERE id=1").fetchone()[0] != policy:
                raise ValueError("AI_BUDGET_SCOPE_OR_POLICY_CHANGED")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _cost(a, b, input_tokens, output_tokens):
        return (a*input_tokens + b*output_tokens + 999_999)//1_000_000

    def save_captures(self, captures):
        with self.transaction() as db:
            encoded = []
            for asin, (product, evidence) in captures.items():
                prior = db.execute("SELECT product,evidence FROM captures WHERE asin=?", (asin,)).fetchone()
                if prior and json.loads(prior["evidence"]) == evidence:
                    previous = json.loads(prior["product"])
                    # DetailState supplies a new collected_at on offline
                    # replay. Preserve the exact earlier audit input when the
                    # capture and every other raw record field are identical.
                    if ({k: v for k, v in previous.items() if k != "collected_at"}
                            == {k: v for k, v in product.items() if k != "collected_at"}):
                        continue
                encoded.append((asin, json.dumps(product, ensure_ascii=False), json.dumps(evidence, ensure_ascii=False)))
            db.executemany("""INSERT INTO captures VALUES (?, ?, ?)
                ON CONFLICT(asin) DO UPDATE SET product=excluded.product, evidence=excluded.evidence""",
                           encoded)

    def captures(self):
        with self.transaction() as db:
            return {r["asin"]: (json.loads(r["product"]), json.loads(r["evidence"]))
                    for r in db.execute("SELECT * FROM captures")}

    def claim(self, key, *, run_id, asin, provider, model, round_number, input_tokens,
              max_output, max_attempts, lookup_only=False):
        price_key = f"{provider}/{model}"
        with self.transaction() as db:
            rows = list(db.execute("SELECT * FROM attempts WHERE cache_key=? ORDER BY attempt", (key,)))
            if rows and rows[-1]["outcome"] == "VERIFIED":
                return "CACHED", rows[-1]["response"]
            if rows and rows[-1]["outcome"] == "RESERVED":
                return "ACTIVE_OR_UNRECONCILED", None
            if lookup_only:
                return "CACHE_MISS", None
            if len(rows) >= max_attempts or (rows and rows[-1]["outcome"] == "FAILED_FINAL"):
                return rows[-1]["diagnostic"] or rows[-1]["outcome"], None
            if db.execute("SELECT 1 FROM attempts WHERE charge > reserved LIMIT 1").fetchone():
                return "AI_BILLING_RECONCILIATION_REQUIRED", None
            rate_in, rate_out = self.rates[price_key]
            reserve = self._cost(rate_in, rate_out, input_tokens, max_output)
            committed = db.execute("SELECT COALESCE(SUM(COALESCE(charge,reserved)),0) FROM attempts").fetchone()[0]
            if committed + reserve > self.limit:
                return "BUDGET_INSUFFICIENT", None
            request_id = uuid.uuid4().hex
            db.execute("""INSERT INTO attempts (id, cache_key, round, attempt, asin, provider, model, run_id,
                reserved, estimate_in, max_out, rate_in, rate_out, outcome)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'RESERVED')""",
                       (request_id, key, round_number, len(rows)+1, asin, provider, model, run_id,
                        reserve, input_tokens, max_output, rate_in, rate_out))
            return "RESERVED", request_id

    def settle(self, request_id, *, reply=None, outcome, verified=None, diagnostic=None):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM attempts WHERE id=?", (request_id,)).fetchone()
            if row is None or row["outcome"] != "RESERVED":
                raise ValueError("AI_BUDGET_UNKNOWN_OR_ALREADY_SETTLED_RESERVATION")
            a = getattr(reply, "input_tokens", None)
            b = getattr(reply, "output_tokens", None)
            known = valid_tokens(a) and valid_tokens(b)
            if known:
                charge = self._cost(row["rate_in"], row["rate_out"], a, b)
                if charge > row["reserved"]:
                    outcome, verified = "FAILED_FINAL", None
                    diagnostic = "AI_USAGE_EXCEEDED_RESERVATION"
            else:
                charge = row["reserved"]
            db.execute("""UPDATE attempts SET input_tokens=?, output_tokens=?, charge=?, usage_known=?,
                outcome=?, response=?, diagnostic=? WHERE id=?""",
                       (a if valid_tokens(a) else None, b if valid_tokens(b) else None, charge, int(known),
                        outcome, verified, diagnostic, request_id))
            return outcome

    def report(self, run_id):
        with self.transaction() as db:
            rows = [dict(r) for r in db.execute(
                "SELECT id,round,attempt,asin,provider,model,reserved,estimate_in,max_out,rate_in,rate_out,input_tokens,"
                "output_tokens,charge,usage_known,outcome,diagnostic FROM attempts WHERE run_id=? ORDER BY rowid", (run_id,))]
            committed = db.execute("SELECT COALESCE(SUM(COALESCE(charge,reserved)),0) FROM attempts").fetchone()[0]
        estimated = sum(r["reserved"] for r in rows)
        actual = sum(r["charge"] if r["charge"] is not None else r["reserved"] for r in rows)
        return {"limit_cny": money(self.limit), "estimated_cost": money(estimated), "actual_cost": money(actual),
                "cumulative_cny": money(committed), "remaining_cny": money(max(0, self.limit-committed)),
                "requests": rows}
