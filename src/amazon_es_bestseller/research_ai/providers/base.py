"""Separate provider protocol for review, with auditable transport metadata."""
from dataclasses import dataclass
import json
from typing import Protocol

from ..schemas import UNCERTAIN, bind_vote
from ...qa.research_release import FIELDS


@dataclass(frozen=True)
class Reply:
    text: str
    resolved_model: str
    input_tokens: int | None
    output_tokens: int | None


class ProviderFailure(RuntimeError):
    def __init__(self, code, *, retryable=False):
        super().__init__(code)
        self.retryable = retryable


class ReviewProvider(Protocol):
    name: str
    model: str
    resolved_model: str
    simulated: bool

    def review(self, packet, messages, *, round_number, max_output_tokens) -> Reply: ...


class FakeProvider:
    name = "fake"
    simulated = True

    def __init__(self, model, fixtures=None):
        self.model = self.resolved_model = model
        self.fixtures = fixtures or {}

    def review(self, packet, messages, *, round_number, max_output_tokens):
        fixture = self.fixtures.get(packet["asin"], {})
        vote = fixture.get(str(round_number))
        if vote is None:
            vote = {"decision": UNCERTAIN, "identity_verified": False, "variation_verified": False,
                    "source_language": "UNKNOWN", "facts": [], "findings": [], "withheld_fields": [],
                    "fields": {f: {"status": "UNRESOLVED", "references": []} for f in FIELDS},
                    "reviewed_evidence_ids": [], "reason": "No simulated verdict supplied."}
        text = json.dumps(bind_vote(vote, packet, self.model), ensure_ascii=False, allow_nan=False)
        return Reply(text, self.resolved_model, None, None)
