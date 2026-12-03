"""Official DeepSeek JSON-mode transport, independent of translation."""
import json
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import ProviderFailure, Reply

ENDPOINT = "https://api.deepseek.com/chat/completions"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class DeepSeekReviewProvider:
    name = "deepseek"
    simulated = False

    def __init__(self, model, resolved_model, api_key, *, authorized, offline):
        if not authorized or offline or not api_key or not resolved_model:
            raise ValueError("AI_PAID_PROVIDER_REQUIRES_EXPLICIT_ONLINE_AUTHORIZATION_AND_CREDENTIALS")
        self.model = model
        self.resolved_model = resolved_model
        self._api_key = api_key
        self._transport = build_opener(_NoRedirect)

    def review(self, packet, messages, *, round_number, max_output_tokens):
        request = Request(ENDPOINT, method="POST", headers={
            "Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json",
        }, data=json.dumps({"model": self.model, "messages": messages, "stream": False,
                            "thinking": {"type": "disabled"}, "max_tokens": max_output_tokens,
                            "response_format": {"type": "json_object"},
                            }, ensure_ascii=False).encode("utf-8"))
        try:
            with self._transport().open(request, timeout=90) as response:
                raw = response.read(4_194_305)
        except HTTPError as exc:
            raise ProviderFailure(f"DEEPSEEK_HTTP_{exc.code}", retryable=exc.code in {429, 500, 502, 503, 504}) from None
        except (URLError, TimeoutError):
            raise ProviderFailure("DEEPSEEK_TRANSPORT_UNKNOWN", retryable=False) from None
        if len(raw) > 4_194_304:
            raise ProviderFailure("DEEPSEEK_RESPONSE_TOO_LARGE")
        try:
            data = json.loads(raw)
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            content = choice["message"].get("content")
            if not isinstance(content, str) or not content.strip() or choice["finish_reason"] != "stop":
                content = ""
            return Reply(content, str(data["model"]), usage.get("prompt_tokens"), usage.get("completion_tokens"))
        except (ValueError, IndexError, KeyError, TypeError, AttributeError):
            raise ProviderFailure("DEEPSEEK_RESPONSE_INVALID") from None
