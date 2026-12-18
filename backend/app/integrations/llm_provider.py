"""Model proposal boundary; deterministic policy remains authoritative."""

import json
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Literal, Protocol

from pydantic import BaseModel, PrivateAttr, field_validator

from app.config import Settings, get_settings
from app.domain.injection_scanner import InjectionStatus, scan_untrusted_text
from app.integrations.embeddings import _azure_token_provider, _foundry_url


class ResolutionProposal(BaseModel):
    # Set only by the local adapter, never by structured model output.
    _input_scan: dict[str, Any] | None = PrivateAttr(default=None)
    recommended_action: Literal[
        "APPROVE_POST", "SHORT_PAY", "REQUEST_CREDIT_MEMO", "ESCALATE", "POLICY_BLOCKED"
    ]
    rationale: str
    cited_clause_ids: list[str]
    suggested_payable_amount: str | None = None
    confidence: str
    provider: Literal["mock", "azure"]

    @field_validator("confidence")
    @classmethod
    def validate_confidence(cls, value: str) -> str:
        try:
            number = Decimal(value)
            if not number.is_finite() or not Decimal(0) <= number <= Decimal(1):
                raise ValueError("confidence must be between 0 and 1")
        except InvalidOperation as exc:
            raise ValueError("confidence must be a decimal string") from exc
        return value


class ResolutionLLMProvider(Protocol):
    async def propose_resolution(
        self, *, case_context: dict[str, Any]
    ) -> ResolutionProposal: ...


def _safe_identifier(value: Any, limit: int = 96) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^A-Za-z0-9 ._/-]", "", value[:limit])


def _blocked(provider: Literal["mock", "azure"], phase: str, reasons: list[str]) -> ResolutionProposal:
    proposal = ResolutionProposal(recommended_action="POLICY_BLOCKED", rationale="Provider input was blocked by the scanner.", cited_clause_ids=[], confidence="1.00", provider=provider)
    proposal._input_scan = {"phase": phase, "reasons": reasons}
    return proposal


def _safe_payload(data: dict[str, Any]) -> list[str]:
    try:
        encoded = json.dumps(data, default=str, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        return ["SERIALIZATION_FAILED"]
    result = scan_untrusted_text(encoded)
    return result.reasons if result.status != InjectionStatus.CLEAN else []


def _safe_context(context: dict[str, Any]) -> dict[str, Any]:
    match = context.get("match_result")
    summary = match if isinstance(match, dict) else {}
    allowed = (
        "evidence_status",
        "status",
        "variance_amount",
        "variance_pct",
        "matched_payable_total",
        "has_line_variance",
        "has_missing_evidence",
        "missing_evidence",
        "header_reconciled",
        "received_qty_delta",
    )
    citations = context.get("citations")
    return {
        "injection_status": context.get("injection_status"),
        "vendor_name": _safe_identifier(context.get("vendor_name")),
        "invoice_total": context.get("invoice_total"),
        "match_result": {key: summary[key] for key in allowed if key in summary},
        "citations": [
            {"clause_id": _safe_identifier(c.get("clause_id"))} for c in citations[:10] if isinstance(c, dict)
        ]
        if isinstance(citations, list)
        else [],
    }


class MockLLMProvider:
    async def propose_resolution(
        self, *, case_context: dict[str, Any]
    ) -> ResolutionProposal:
        data = _safe_context(case_context)
        reasons = _safe_payload(data)
        if reasons:
            return _blocked("mock", "provider_context", reasons)
        match = data["match_result"]
        citations = [
            str(c["clause_id"]) for c in data["citations"] if c.get("clause_id")
        ]
        action: Literal[
            "APPROVE_POST",
            "SHORT_PAY",
            "REQUEST_CREDIT_MEMO",
            "ESCALATE",
            "POLICY_BLOCKED",
        ]
        payable = None
        if data["injection_status"] != "CLEAN":
            action, reason = (
                "POLICY_BLOCKED",
                "Untrusted content is quarantined or has not been scanned.",
            )
        elif not match or match.get("variance_amount") is None:
            action, reason = "ESCALATE", "Matching evidence is incomplete."
        elif (
            match.get("missing_evidence")
            or match.get("has_missing_evidence")
            or match.get("header_reconciled") is False
            or match.get("evidence_status") == "MISSING_EVIDENCE"
        ):
            action, reason = "ESCALATE", "Required matching evidence is missing."
        elif match.get("has_line_variance") or str(
            match.get("variance_amount")
        ) not in ("0", "0.0", "0.00", "0.0000"):
            if match.get("matched_payable_total") is not None:
                action, reason = (
                    "SHORT_PAY",
                    "Review the payable amount against matching evidence.",
                )
                payable = str(match["matched_payable_total"])
            else:
                action, reason = "ESCALATE", "Variance requires review."
        else:
            action, reason = "APPROVE_POST", "Matching evidence reports no variance."
        return ResolutionProposal(
            recommended_action=action,
            rationale=reason,
            cited_clause_ids=citations,
            suggested_payable_amount=payable,
            confidence="1.00",
            provider="mock",
        )


class AzureResolutionLLMProvider:
    def __init__(self, settings: Settings, *, client: Any = None) -> None:
        self.settings = settings
        self._credential: Any = None
        if client is None:
            if settings.azure_use_workload_identity:
                from azure.identity.aio import DefaultAzureCredential
                self._credential = DefaultAzureCredential()
            credential = (
                _azure_token_provider(self._credential)
                if settings.azure_use_workload_identity
                else None
            )
            if settings.azure_openai_mode == "classic":
                from langchain_openai import AzureChatOpenAI

                kwargs: dict[str, Any] = {
                    "azure_endpoint": settings.azure_openai_endpoint,
                    "api_version": settings.azure_openai_api_version,
                    "azure_deployment": settings.azure_openai_deployment,
                }
                if credential:
                    kwargs["azure_ad_async_token_provider"] = credential
                else:
                    kwargs["api_key"] = settings.azure_openai_api_key
                client = AzureChatOpenAI(**kwargs)
            else:
                from openai import AsyncOpenAI

                client = AsyncOpenAI(
                    base_url=_foundry_url(settings.azure_openai_endpoint),
                    api_key=credential or settings.azure_openai_api_key,
                )
        self.client = client

    async def aclose(self) -> None:
        try:
            if self.settings.azure_openai_mode == "classic":
                sync_client = getattr(self.client, "root_client", None)
                async_client = getattr(self.client, "root_async_client", None)
                try:
                    if sync_client is not None:
                        sync_client.close()
                finally:
                    if async_client is not None:
                        await async_client.close()
            else:
                await self.client.close()
        finally:
            if self._credential is not None:
                await self._credential.close()

    async def propose_resolution(
        self, *, case_context: dict[str, Any]
    ) -> ResolutionProposal:
        safe = _safe_context(case_context)
        reasons = _safe_payload(safe)
        if reasons:
            return _blocked("azure", "provider_context", reasons)
        if safe["injection_status"] != "CLEAN":
            proposal = await MockLLMProvider().propose_resolution(
                case_context=case_context
            )
            return proposal.model_copy(update={"provider": "azure"})
        prompt = (
            "Propose an invoice resolution from this structured evidence. Policy decides the final outcome. "
            + json.dumps(safe, default=str)
        )
        prompt_scan = scan_untrusted_text(prompt)
        if prompt_scan.status != InjectionStatus.CLEAN:
            return _blocked("azure", "provider_message", prompt_scan.reasons)
        if self.settings.azure_openai_mode == "classic":
            response = await self.client.with_structured_output(
                ResolutionProposal
            ).ainvoke(prompt)
            data = (
                response.model_dump()
                if isinstance(response, ResolutionProposal)
                else dict(response)
            )
        else:
            response = await self.client.beta.chat.completions.parse(
                model=self.settings.azure_openai_deployment,
                messages=[{"role": "user", "content": prompt}],
                response_format=ResolutionProposal,
            )
            parsed = response.choices[0].message.parsed
            if parsed is None:
                raise ValueError("Azure returned no structured resolution")
            data = (
                parsed.model_dump()
                if isinstance(parsed, ResolutionProposal)
                else dict(parsed)
            )
        data["provider"] = "azure"
        return ResolutionProposal.model_validate(data)


@lru_cache(maxsize=1)
def _default_provider() -> ResolutionLLMProvider:
    return get_llm_provider(get_settings())


async def close_cached_llm_provider() -> None:
    if _default_provider.cache_info().currsize:
        provider = _default_provider()
        if isinstance(provider, AzureResolutionLLMProvider):
            await provider.aclose()
        _default_provider.cache_clear()


def get_llm_provider(settings: Settings | None = None) -> ResolutionLLMProvider:
    if settings is None:
        return _default_provider()
    return (
        AzureResolutionLLMProvider(settings)
        if settings.llm_provider == "azure"
        else MockLLMProvider()
    )
