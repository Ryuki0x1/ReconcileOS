"""HTTP validation and live PostgreSQL + ASGI Legacy ERP end-to-end API tests."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.case_schemas import (
    CaseDecisionRequest,
    SimulatorRunRequest,
    WebhookInvoiceRequest,
)
from app.config import get_settings
from app.db.checkpoint import checkpoint_saver
from app.db.engine import get_engine, get_session_factory
from app.db.idempotency_store import (
    complete_idempotency_record,
    reserve_erp_intent,
)
from app.db.session import tenant_session
from app.graph.state import make_thread_id
from app.integrations.llm_provider import ResolutionProposal
from app.main import app
from app.services import case_service
from app.services.seed_service import seed_demo_data

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _use_trusted_webhook_fixture(monkeypatch):
    """These posting/recovery tests model an attesting connector after authentication."""
    from dataclasses import replace

    from app.api import webhooks
    from app.domain.supplier_origin import WebhookOrigin

    original = webhooks._authorize_webhook

    async def authorize(*args, **kwargs):
        authorization = await original(*args, **kwargs)
        return replace(authorization, origin=WebhookOrigin.ATTESTED_SIGNED)

    monkeypatch.setattr(webhooks, "_authorize_webhook", authorize)


def _valid_webhook_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "external_event_id": "evt-001",
        "external_invoice_id": "INV-1001",
        "vendor_name": "Apex Components",
        "vendor_code": "V-APX-100",
        "po_number": "PO-ACME-1001",
        "currency": "USD",
        "invoice_total": "1000.00",
        "subtotal": "1000.00",
        "tax_amount": "0.00",
        "line_items": [
            {
                "line_number": 1,
                "sku": "APX-100",
                "quantity": "100",
                "unit_price": "10.00",
            }
        ],
        "dispute_email": None,
        "schema_version": "v2",
    }
    payload.update(overrides)
    return payload


@pytest.mark.integration
@pytest.mark.asyncio
async def test_new_erp_intents_record_case_owner(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from uuid import UUID

    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        response = await client.post(
            "/api/v1/webhooks/erp/invoice", json=_valid_webhook_payload(),
            headers={**headers, "X-Idempotency-Key": "owner-intake"},
        )
        assert response.status_code == 200, response.text
        case_id = UUID(response.json()["case_id"])
        me = (await client.get("/api/v1/auth/me", headers=headers)).json()
        tenant_id = UUID(me["tenant"]["id"])
        async with tenant_session(tenant_id) as session:
            case = (await session.execute(text(
                "SELECT external_invoice_id, policy_version FROM exception_cases WHERE id=:id"
            ), {"id": case_id})).one()
            owners = (await session.execute(text(
                "SELECT r.idempotency_key, o.case_id, o.external_invoice_id "
                "FROM erp_intent_owners o JOIN idempotency_records r ON r.id=o.intent_id "
                "WHERE o.case_id=:id"
            ), {"id": case_id})).all()
        assert owners == [(f"case:{case_id}", case_id, case.external_invoice_id)], response.json()
        for key in ("custom-automatic", "custom-decision"):
            result = await reserve_erp_intent(
                tenant_id, "erp_resolution", key, {"amount": "1"},
                expected_policy_version=case.policy_version, owner_case_id=str(case_id),
            )
            assert result["action"] == "PROCEED_NEW"
        async with tenant_session(tenant_id) as session:
            rows = (await session.execute(text(
                "SELECT r.idempotency_key, o.case_id, o.external_invoice_id "
                "FROM idempotency_records r LEFT JOIN erp_intent_owners o ON o.intent_id=r.id "
                "WHERE r.scope='erp_resolution' AND r.idempotency_key IN "
                "('custom-automatic', 'custom-decision') ORDER BY r.idempotency_key"
            ))).all()
        assert rows == [
            ("custom-automatic", case_id, case.external_invoice_id),
            ("custom-decision", case_id, case.external_invoice_id),
        ]
        async with tenant_session(uuid4()) as session:
            assert (await session.execute(text("SELECT count(*) FROM erp_intent_owners"))).scalar_one() == 0
        async with tenant_session(tenant_id) as session:
            privileges = (await session.execute(text(
                "SELECT has_table_privilege(current_user, 'public.erp_intent_owners', 'UPDATE'), "
                "has_table_privilege(current_user, 'public.erp_intent_owners', 'DELETE')"
            ))).one()
            assert privileges == (False, False)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_case_detail_separates_provider_scan_from_clean_email(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    class LocallyBlockedProvider:
        async def propose_resolution(self, *, case_context: dict[str, Any]) -> ResolutionProposal:
            assert case_context["injection_status"] == "CLEAN"
            proposal = ResolutionProposal(
                recommended_action="POLICY_BLOCKED", rationale="Local scanner blocked provider input",
                cited_clause_ids=[], confidence="1.00", provider="mock",
            )
            proposal._input_scan = {
                "phase": "provider_message", "reasons": ["INPUT_SIZE_LIMIT_EXCEEDED"],
            }
            return proposal

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        analyst = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        monkeypatch.setattr(case_service, "get_llm_provider", LocallyBlockedProvider)
        payload = _valid_webhook_payload(
            external_invoice_id="INV-PROVIDER-SCAN",
            dispute_email={
                "message_id": "test-message", "sender": "vendor@example.test",
                "subject": "Invoice evidence", "received_at": "2026-12-17T00:00:00Z",
                "body_text": "Please review this invoice.",
            },
        )
        response = await client.post(
            "/api/v1/webhooks/erp/invoice", json=payload,
            headers={**analyst, "X-Idempotency-Key": "provider-scan"},
        )
        assert response.status_code == 200, response.text
        detail = await client.get(f"/api/v1/cases/{response.json()['case_id']}", headers=analyst)
        assert detail.status_code == 200, detail.text
        case = detail.json()
        assert case["case_summary"]["injection_status"] == "QUARANTINED"
        assert case["provider_input_scan"] == {
            "phase": "provider_message", "reasons": ["INPUT_SIZE_LIMIT_EXCEEDED"],
        }
        assert case["dispute_email"]["injection_status"] == "CLEAN"
        assert case["dispute_email"]["detector_reason"] is None


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("escalation_overlaps_mismatch", [False, True])
async def test_exact_intake_replay_recovers_a_late_erp_receipt(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    escalation_overlaps_mismatch: bool,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        asgi_erp = env["erp_transport"]
        analyst = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        auditor = await env["demo_headers"](client, tenant_slug="acme-industrial", role="auditor")
        receipt_mode = "hidden"
        post_calls = 0
        receipt_calls = 0
        posting_id = None
        delay_next_receipt = False
        receipt_waiting = asyncio.Event()
        release_receipt = asyncio.Event()

        class LateReceiptTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal post_calls, receipt_calls, posting_id, delay_next_receipt
                if request.url.path.endswith("/post-resolution"):
                    post_calls += 1
                    result = await asgi_erp.handle_async_request(request)
                    assert result.status_code == 200
                    posting_id = json.loads(await result.aread())["erp_posting_id"]
                    raise httpx.ReadTimeout("ERP committed but the response was lost", request=request)
                if request.url.path.endswith("/posting-receipt"):
                    receipt_calls += 1
                    if receipt_mode == "hidden":
                        return httpx.Response(404)
                    result = await asgi_erp.handle_async_request(request)
                    if receipt_mode == "wrong_digest":
                        receipt = json.loads(await result.aread())
                        return httpx.Response(200, json={**receipt, "payload_hash": "0" * 64})
                    if delay_next_receipt:
                        delay_next_receipt = False
                        receipt_waiting.set()
                        await release_receipt.wait()
                    return result
                return await asgi_erp.handle_async_request(request)

        monkeypatch.setattr(case_service, "get_erp_transport", LateReceiptTransport)
        path = "/api/v1/webhooks/erp/invoice"
        payload = _valid_webhook_payload(external_invoice_id="INV-LATE-RECEIPT")
        headers = {**analyst, "X-Idempotency-Key": "late-intake-receipt"}
        ambiguous = await client.post(path, json=payload, headers=headers)
        assert ambiguous.status_code == 504, ambiguous.text
        assert ambiguous.json()["error_code"] == "ERP_OUTCOME_UNKNOWN"
        case_id = ambiguous.json()["detail"]["case_id"]

        hidden = await client.post(path, json=payload, headers=headers)
        assert hidden.status_code == 504, hidden.text
        receipt_mode = "wrong_digest"
        detail_path = f"/api/v1/cases/{case_id}"
        if escalation_overlaps_mismatch:
            original_fence = case_service._case_decision_fence
            escalation_has_snapshot = asyncio.Event()
            continue_escalation = asyncio.Event()

            @asynccontextmanager
            async def pause_after_snapshot(*args, **kwargs):
                async with original_fence(*args, **kwargs) as snapshot:
                    escalation_has_snapshot.set()
                    await continue_escalation.wait()
                    yield snapshot

            monkeypatch.setattr(case_service, "_case_decision_fence", pause_after_snapshot)
            escalation = asyncio.create_task(client.post(
                f"{detail_path}/decisions",
                json={
                    "decision": "ESCALATE", "note": "Review unresolved posting",
                    "escalation_target": "finance", "expected_checkpoint_version": 1,
                    "expected_policy_version": 1,
                },
                headers={**analyst, "X-Idempotency-Key": "escalate-during-receipt-retry"},
            ))
            try:
                await asyncio.wait_for(escalation_has_snapshot.wait(), timeout=2)
                mismatched = await client.post(path, json=payload, headers=headers)
                assert mismatched.status_code == 504, mismatched.text
            finally:
                continue_escalation.set()
                escalated = await escalation
            assert escalated.status_code == 200, escalated.text
            detail = await client.get(detail_path, headers=analyst)
            assert detail.status_code == 200, detail.text
            case = detail.json()
            assert case["case_summary"]["status"] == "ESCALATED"
            assert [event["node_name"] for event in case["timeline_events"][-2:]] == [
                "erp_receipt_payload_mismatch", "human_escalation",
            ]
            assert receipt_calls == 3
            assert post_calls == 1
            return

        for _ in range(2):
            mismatched = await client.post(path, json=payload, headers=headers)
            assert mismatched.status_code == 504, mismatched.text
        unresolved = await client.get(detail_path, headers=analyst)
        assert unresolved.json()["case_summary"]["pause_reason"] == "UNKNOWN_OUTCOME"

        receipt_mode = "visible"
        wrong_body = await client.post(
            path, json={**payload, "external_event_id": "different-event"}, headers=headers,
        )
        assert wrong_body.status_code == 409
        assert wrong_body.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        thread_id = make_thread_id(env["tenants"]["acme-industrial"], case_id)
        async with checkpoint_saver(exclusive_thread_id=thread_id):
            contended = await client.post(path, json=payload, headers=headers)
            assert contended.status_code == 504, contended.text
        delay_next_receipt = True
        overlapping = asyncio.create_task(client.post(path, json=payload, headers=headers))
        try:
            await asyncio.wait_for(receipt_waiting.wait(), timeout=2)
            recovered = await client.post(path, json=payload, headers=headers)
        finally:
            release_receipt.set()
            overlap_result = await overlapping
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["case_id"] == case_id
        assert recovered.json()["status"] == "AUTO_APPROVED"
        assert overlap_result.status_code == 200, overlap_result.text
        assert overlap_result.json()["case_id"] == case_id
        assert overlap_result.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        detail = await client.get(detail_path, headers=analyst)
        assert detail.status_code == 200, detail.text
        assert detail.json()["case_summary"]["erp_posting_id"] == posting_id
        assert detail.json()["case_summary"]["checkpoint_version"] == 2
        timeline = detail.json()["timeline_events"]
        assert [event["node_name"] for event in timeline].count("erp_receipt_payload_mismatch") == 1
        assert timeline[-1]["node_name"] == "erp_receipt_reconciled"
        audit = await client.get(f"{detail_path}/audit", headers=auditor)
        assert audit.status_code == 200, audit.text
        assert sum(event["action"] == "ERP_RECEIPT_RECONCILED"
                   for event in audit.json()["audit_events"]) == 1
        assert sum(event["action"] == "ERP_RECEIPT_PAYLOAD_MISMATCH"
                   for event in audit.json()["audit_events"]) == 1
        replay = await client.post(path, json=payload, headers=headers)
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert receipt_calls == 7
        assert post_calls == 1


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("escalated", [False, True])
async def test_late_approval_receipt_preserves_actor_and_current_case(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    escalated: bool,
) -> None:
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        asgi_erp = env["erp_transport"]
        headers = env["demo_headers"]
        analyst = await headers(client, tenant_slug="acme-industrial", role="analyst")
        approver = await headers(client, tenant_slug="acme-industrial", role="finance_approver")
        other_approver = await headers(
            client, tenant_slug="acme-industrial", role="finance_approver", actor_suffix="other",
        )
        created = await client.post(
            "/api/v1/simulator/run", json={"scenario_id": "contract_tier_price_variance"},
            headers={**analyst, "X-Idempotency-Key": "late-approval-fixture"},
        )
        assert created.status_code == 200, created.text
        case_id = created.json()["case_id"]
        detail_path = f"/api/v1/cases/{case_id}"
        decision_path = f"{detail_path}/decisions"
        receipt_mode = "hidden"
        requests = []

        class ApprovalReceiptTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/post-resolution"):
                    requests.append("POST")
                    async with tenant_session(env["tenants"]["acme-industrial"]) as session:
                        link = (await session.execute(text(
                            "SELECT response_json FROM idempotency_records "
                            "WHERE scope = :scope AND idempotency_key = 'late-approval' "
                            "AND outcome = 'IN_FLIGHT'"
                        ), {"scope": f"decision:{case_id}"})).scalar_one()
                        intent = (await session.execute(text(
                            "SELECT attempt_generation, request_hash FROM idempotency_records "
                            "WHERE scope = 'erp_resolution' AND idempotency_key = :erp_key"
                        ), {"erp_key": f"case:{case_id}"})).one()
                    assert link["approval_dispatch"] == {
                        "erp_key": f"case:{case_id}", "erp_generation": intent.attempt_generation,
                        "erp_request_hash": intent.request_hash, "case_version": 1,
                        "thread_id": make_thread_id(env["tenants"]["acme-industrial"], case_id),
                    }
                    posted = await asgi_erp.handle_async_request(request)
                    assert posted.status_code == 200
                    raise httpx.ReadTimeout("Response lost after ERP commit", request=request)
                if request.url.path.endswith("/posting-receipt"):
                    requests.append("GET")
                    if receipt_mode == "hidden":
                        return httpx.Response(404)
                    receipt = await asgi_erp.handle_async_request(request)
                    if receipt_mode == "mismatch":
                        body = json.loads(await receipt.aread())
                        return httpx.Response(200, json={**body, "payload_hash": "0" * 64})
                    return receipt
                return await asgi_erp.handle_async_request(request)

        monkeypatch.setattr(case_service, "get_erp_transport", ApprovalReceiptTransport)
        key = {"X-Idempotency-Key": "late-approval"}
        payload = {
            "decision": "APPROVE_POST", "note": "Approve after reviewing evidence",
            "expected_checkpoint_version": 1, "expected_policy_version": 1,
        }
        tenant = env["tenants"]["acme-industrial"]
        async with checkpoint_saver(exclusive_thread_id=make_thread_id(tenant, case_id)):
            busy = await client.post(decision_path, json=payload, headers={**approver, **key})
        assert busy.status_code == 409, busy.text
        assert busy.json()["error_code"] == "CHECKPOINT_WRITER_BUSY"
        assert not requests
        async with tenant_session(tenant) as session:
            failed = (await session.execute(text(
                "SELECT outcome, response_json IS NULL FROM idempotency_records "
                "WHERE scope = :scope AND idempotency_key = 'late-approval'"
            ), {"scope": f"decision:{case_id}"})).one()
            original_ledger = (await session.execute(text(
                "SELECT ledger_json FROM exception_cases WHERE id = CAST(:case_id AS uuid)"
            ), {"case_id": case_id})).scalar_one()
        assert failed == ("FAILED", True)
        ambiguous = await client.post(decision_path, json=payload, headers={**approver, **key})
        assert ambiguous.status_code == 504, ambiguous.text
        assert ambiguous.json()["error_code"] == "ERP_OUTCOME_UNKNOWN"
        async with checkpoint_saver() as saver:
            checkpoint = await saver.aget_tuple({
                "configurable": {"thread_id": make_thread_id(tenant, case_id)}
            })
        assert checkpoint is not None
        origin = checkpoint.checkpoint["channel_values"]["human_decision"]["approval_origin"]
        assert origin["request_key"] == key["X-Idempotency-Key"]
        async with tenant_session(tenant) as session:
            attempt = (await session.execute(text(
                "SELECT request_hash, attempt_generation FROM idempotency_records "
                "WHERE scope = :scope AND idempotency_key = 'late-approval'"
            ), {"scope": f"decision:{case_id}"})).one()
        assert origin["request_hash"] == attempt.request_hash
        assert origin["generation"] == attempt.attempt_generation
        assert origin["checkpoint_id"] == original_ledger["checkpoint_id"]
        assert origin["interrupt_id"] == original_ledger["interrupt_id"]
        missing = await client.post(decision_path, json=payload, headers={**approver, **key})
        assert missing.status_code == 504, missing.text
        receipt_mode = "mismatch"
        mismatched = await client.post(decision_path, json=payload, headers={**approver, **key})
        assert mismatched.status_code == 504, mismatched.text

        receipt_mode = "visible"
        wrong_actor = await client.post(decision_path, json=payload, headers={**other_approver, **key})
        assert wrong_actor.status_code == 409, wrong_actor.text
        assert wrong_actor.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        assert requests == ["POST", "GET", "GET", "GET"]
        if escalated:
            manual = await client.post(
                decision_path, json={
                    "decision": "ESCALATE", "note": "Review unresolved posting",
                    "escalation_target": "finance", "expected_checkpoint_version": 2,
                    "expected_policy_version": 1,
                }, headers={**approver, "X-Idempotency-Key": "escalate-before-receipt"},
            )
            assert manual.status_code == 200, manual.text

        recovery = await client.post(decision_path, json=payload, headers={**approver, **key})
        assert requests == ["POST", "GET", "GET", "GET", "GET"]
        detail = await client.get(detail_path, headers=approver)
        assert detail.status_code == 200, detail.text
        case = detail.json()["case_summary"]
        if escalated:
            assert recovery.status_code == 504, recovery.text
            assert case["status"] == "ESCALATED"
            assert case["erp_posting_id"] is None
        else:
            assert recovery.status_code == 200, recovery.text
            settled = recovery.json()
            assert settled["decision_outcome"] == "POSTED_TO_ERP"
            assert settled["approvals_received"] == case["approvals_received"]
            assert len(settled["approvals_received"]) == 1
            assert settled["erp_posting_id"] == case["erp_posting_id"]
            assert case["status"] == "APPROVED_POSTED"
            assert case["checkpoint_version"] == 3
            replayed = await client.post(decision_path, json=payload, headers={**approver, **key})
            assert replayed.status_code == 200, replayed.text
            assert replayed.json()["decision_outcome"] == "REPLAY_IGNORED"
            assert requests == ["POST", "GET", "GET", "GET", "GET"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_exact_approval_retry_recovers_after_projection_rollback(
    integration_urls, monkeypatch, tmp_path,
):
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        headers = env["demo_headers"]
        analyst = await headers(client, tenant_slug="acme-industrial", role="analyst")
        approver = await headers(client, tenant_slug="acme-industrial", role="finance_approver")
        created = await client.post(
            "/api/v1/simulator/run", json={"scenario_id": "contract_tier_price_variance"},
            headers={**analyst, "X-Idempotency-Key": "abandoned-approval-setup"},
        )
        assert created.status_code == 200, created.text
        case_id = created.json()["case_id"]
        path = f"/api/v1/cases/{case_id}/decisions"
        payload = {
            "decision": "APPROVE_POST", "note": "Approve verified invoice",
            "expected_checkpoint_version": 1, "expected_policy_version": 1,
        }
        request_headers = {**approver, "X-Idempotency-Key": "abandoned-approval"}
        posts = 0
        post_resolution = case_service.LegacyERPClient.post_resolution

        async def count_post(*args, **kwargs):
            nonlocal posts
            posts += 1
            return await post_resolution(*args, **kwargs)

        async def interrupt_projection(*args, **kwargs):
            raise RuntimeError("Fixture interrupted case projection")

        monkeypatch.setattr(case_service.LegacyERPClient, "post_resolution", count_post)
        with monkeypatch.context() as patch:
            patch.setattr(case_service, "append_audit_event", interrupt_projection)
            with pytest.raises(RuntimeError, match="Fixture interrupted"):
                await client.post(path, json=payload, headers=request_headers)
        assert posts == 1
        before = await client.get(f"/api/v1/cases/{case_id}", headers=approver)
        assert before.json()["case_summary"]["status"] == "HITL_PAUSED"
        mismatch = await client.post(
            path, json={**payload, "note": "Different approval"}, headers=request_headers,
        )
        assert mismatch.status_code == 409
        thread = make_thread_id(env["tenants"]["acme-industrial"], case_id)
        async with checkpoint_saver() as saver:
            latest = await saver.aget_tuple({"configurable": {"thread_id": thread}})
        assert latest is not None
        checkpoint = latest.checkpoint["channel_values"]
        source_id = checkpoint["human_decision"]["approval_origin"]["checkpoint_id"]
        assert latest.parent_config is not None
        preterminal_id = latest.parent_config["configurable"]["checkpoint_id"]
        assert preterminal_id not in (source_id, latest.checkpoint["id"])
        build_graph = case_service.build_reconciliation_graph
        pinned_reads = []

        def graph_with_pending_overlay(*args, **kwargs):
            graph = build_graph(*args, **kwargs)
            read_state = graph.aget_state

            async def state_with_pending_overlay(config):
                if config["configurable"].get("checkpoint_id"):
                    pinned_reads.append(config["configurable"]["checkpoint_id"])
                    saved = await read_state(config)
                    assert "post_erp_resolution" in saved.next
                    return saved
                completed = await read_state(latest.config)
                return completed._replace(config={
                    "configurable": {"thread_id": thread, "checkpoint_id": preterminal_id},
                })

            graph.aget_state = state_with_pending_overlay
            return graph

        @asynccontextmanager
        async def only_preterminal_committed(**kwargs):
            async with checkpoint_saver(**kwargs) as saver:
                read = saver.aget_tuple

                async def read_without_terminal(config):
                    if not config["configurable"].get("checkpoint_id"):
                        config = {"configurable": {"thread_id": thread, "checkpoint_id": preterminal_id}}
                    return await read(config)

                monkeypatch.setattr(saver, "aget_tuple", read_without_terminal)
                yield saver

        with monkeypatch.context() as patch:
            patch.setattr(case_service, "checkpoint_saver", only_preterminal_committed)
            patch.setattr(case_service, "build_reconciliation_graph", graph_with_pending_overlay)
            pending = await client.post(path, json=payload, headers=request_headers)
        assert pending.status_code == 409, pending.text
        assert pending.json()["error_code"] == "IDEMPOTENCY_IN_FLIGHT"
        assert pinned_reads == [preterminal_id]

        def graph_with_legacy_terminal(*args, **kwargs):
            graph = build_graph(*args, **kwargs)
            read_state = graph.aget_state

            async def state_without_provider(config):
                saved = await read_state(config)
                values = saved.values
                human = values["human_decision"]
                origin = {key: value for key, value in human["approval_origin"].items()
                          if key != "timeline_provider"}
                return saved._replace(values={**values, "human_decision": {**human, "approval_origin": origin}})

            graph.aget_state = state_without_provider
            return graph

        with monkeypatch.context() as patch:
            patch.setattr(case_service, "build_reconciliation_graph", graph_with_legacy_terminal)
            legacy = await client.post(path, json=payload, headers=request_headers)
        assert legacy.status_code == 409, legacy.text
        assert legacy.json()["error_code"] == "IDEMPOTENCY_IN_FLIGHT"
        async with tenant_session(env["tenants"]["acme-industrial"]) as session:
            current_case = (await session.execute(text(
                "SELECT status, checkpoint_version FROM exception_cases WHERE id = CAST(:case AS uuid)"
            ), {"case": case_id})).one()
            current_attempt = (await session.execute(text(
                "SELECT outcome FROM idempotency_records WHERE scope = :scope AND idempotency_key = :key"
            ), {"scope": f"decision:{case_id}", "key": request_headers["X-Idempotency-Key"]})).scalar_one()
            assert current_case == ("HITL_PAUSED", 1)
            assert current_attempt == "IN_FLIGHT"
            await session.execute(text(
                "UPDATE exception_cases SET llm_provider = 'azure' WHERE id = CAST(:case AS uuid)"
            ), {"case": case_id})
        def graph_with_llm_timeline(*args, **kwargs):
            graph = build_graph(*args, **kwargs)
            read_state = graph.aget_state

            async def state_with_llm_event(config):
                saved = await read_state(config)
                # This resume fixture need not carry an LLM event. Supply one
                # to exercise attribution independently of the graph reducer.
                timeline = [*saved.values["timeline_events"], {"event": "LLM_PROPOSED"}]
                return saved._replace(values={**saved.values, "timeline_events": timeline})

            graph.aget_state = state_with_llm_event
            return graph

        with monkeypatch.context() as patch:
            patch.setattr(case_service, "build_reconciliation_graph", graph_with_llm_timeline)
            recovered = await client.post(path, json=payload, headers=request_headers)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["status"] == "APPROVED_POSTED"
        assert recovered.json()["erp_posting_id"]
        assert len(recovered.json()["approvals_received"]) == 1
        detail = await client.get(f"/api/v1/cases/{case_id}", headers=approver)
        assert detail.json()["case_summary"]["pause_reason"] == checkpoint.get("pause_reason")
        assert detail.json()["case_summary"]["llm_provider"] == "azure"
        llm_events = [event for event in detail.json()["timeline_events"] if event["node_name"] == "llm_proposed"]
        assert llm_events
        assert {event["provider"] for event in llm_events} == {"mock"}
        auditor = await headers(client, tenant_slug="acme-industrial", role="auditor")
        audit = await client.get(f"/api/v1/cases/{case_id}/audit", headers=auditor)
        events = [event for event in audit.json()["audit_events"] if event["action"] == "DECISION_APPROVE_POST"]
        assert len(events) == 1
        event = events[0]
        assert event["reason"] == payload["note"]
        assert event["before_state"]["policy_version"] == payload["expected_policy_version"]
        assert event["after_state"]["policy_version"] == checkpoint["policy_version"]
        assert event["after_state"]["pause_reason"] == checkpoint.get("pause_reason")
        assert event["after_state"]["approvals_count"] == 1
        replay = await client.post(path, json=payload, headers=request_headers)
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert posts == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_superseded_intake_exception_preserves_current_attempt(integration_urls, monkeypatch, tmp_path):
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        tenant = env["tenants"]["acme-industrial"]
        analyst = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        key = "superseded-intake"
        invoice_id = "INV-SUPERSEDED-INTAKE"

        async def interrupted_workflow(*args, **kwargs):
            async with tenant_session(tenant) as session:
                await session.execute(text(
                    "UPDATE idempotency_records SET attempt_generation = 2 "
                    "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
                ), {"key": key})
            raise case_service.DomainError(422, "FINANCIAL_PRECISION_EXCEEDED", "Fixture rejection")

        monkeypatch.setattr(case_service, "run_case_workflow", interrupted_workflow)
        result = await client.post(
            "/api/v1/webhooks/erp/invoice",
            headers={**analyst, "X-Idempotency-Key": key},
            json=_valid_webhook_payload(external_invoice_id=invoice_id),
        )
        assert result.status_code == 409, result.text
        assert result.json()["error_code"] == "INTAKE_FENCE_LOST"
        async with tenant_session(tenant) as session:
            attempt = (await session.execute(text(
                "SELECT attempt_generation, outcome FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": key})).one()
            case = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version FROM exception_cases "
                "WHERE external_invoice_id = :invoice"
            ), {"invoice": invoice_id})).one()
        assert attempt == (2, "IN_FLIGHT")
        assert case == ("INGESTING", None, 1)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_checkpoint_identity_and_redacted_failure_logging(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        approver = await env["demo_headers"](client, tenant_slug="acme-industrial", role="finance_approver")
        payload = _valid_webhook_payload(
            external_event_id="checkpoint-test", external_invoice_id="INV-CHECKPOINT-TEST",
            vendor_name="Forge Supply", vendor_code="V-FRG-300", po_number="PO-ACME-3003", invoice_total="800.00",
            subtotal="800.00", line_items=[{"line_number": 1, "sku": "FRG-300",
                                           "quantity": "100", "unit_price": "8.00"}],
        )
        response = await client.post("/api/v1/webhooks/erp/invoice", json=payload,
                                     headers={**headers, "X-Idempotency-Key": "checkpoint-intake"})
        assert response.status_code == 200, response.text
        case_id = response.json()["case_id"]
        assert response.json()["status"] == "HITL_PAUSED"
        tenant_id = env["tenants"]["acme-industrial"]
        async with tenant_session(tenant_id) as session:
            original = (await session.execute(text(
                "SELECT ledger_json FROM exception_cases WHERE id = CAST(:id AS uuid)"
            ), {"id": case_id})).scalar_one()
        assert original["checkpoint_id"] and original["interrupt_id"]
        for field in ("checkpoint_id", "interrupt_id"):
            async with tenant_session(tenant_id) as session:
                await session.execute(text(
                    "UPDATE exception_cases SET ledger_json = jsonb_set(ledger_json, "
                    "CAST(:path AS text[]), to_jsonb(CAST(:value AS text))) "
                    "WHERE id = CAST(:id AS uuid)"
                ), {"id": case_id, "path": "{" + field + "}", "value": "mismatch"})
            decision = await client.post(
                f"/api/v1/cases/{case_id}/decisions",
                json={"decision": "SHORT_PAY", "note": "Review partial delivery",
                      "short_pay_amount": "600.00", "expected_checkpoint_version": 1,
                      "expected_policy_version": 1},
                headers={**approver, "X-Idempotency-Key": f"bad-{field}"},
            )
            assert decision.status_code == 409, decision.text
            assert decision.json()["error_code"] == "STALE_CASE_CONFLICT"
            async with tenant_session(tenant_id) as session:
                await session.execute(text(
                    "UPDATE exception_cases SET ledger_json = jsonb_set(ledger_json, "
                    "CAST(:path AS text[]), to_jsonb(CAST(:value AS text))) "
                    "WHERE id = CAST(:id AS uuid)"
                ), {"id": case_id, "path": "{" + field + "}", "value": original[field]})

        async def fail_workflow(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("synthetic-secret-marker")

        monkeypatch.setattr(case_service, "run_case_workflow", fail_workflow)
        failed = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json={**payload, "external_invoice_id": "INV-REDACTED-FAILURE"},
            headers={**headers, "X-Idempotency-Key": "redacted-failure",
                     "X-Correlation-ID": "redaction-test-correlation"},
        )
        assert failed.status_code == 502
        assert "synthetic-secret-marker" not in failed.text
        assert "synthetic-secret-marker" not in caplog.text
        assert failed.json()["correlation_id"] == "redaction-test-correlation"
        assert "redaction-test-correlation" in caplog.text

        async def fail_after_erp(graph: Any, state: dict[str, Any]) -> Any:
            await reserve_erp_intent(
                state["tenant_id"], "erp_resolution", f"case:{state['case_id']}", {},
                expected_policy_version=1, owner_case_id=state["case_id"],
            )
            raise RuntimeError("synthetic-secret-marker")

        monkeypatch.setattr(case_service, "run_case_workflow", fail_after_erp)
        unknown = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json={**payload, "external_invoice_id": "INV-UNKNOWN-FAILURE"},
            headers={**headers, "X-Idempotency-Key": "unknown-failure",
                     "X-Correlation-ID": "unknown-failure-correlation"},
        )
        assert unknown.status_code == 504, unknown.text
        assert unknown.json()["error_code"] == "ERP_OUTCOME_UNKNOWN"
        assert unknown.json()["correlation_id"] == "unknown-failure-correlation"
        assert "unknown-failure-correlation" in caplog.text
        assert "synthetic-secret-marker" not in caplog.text
        async with tenant_session(tenant_id) as session:
            case = (await session.execute(text(
                "SELECT status, pause_reason FROM exception_cases "
                "WHERE external_invoice_id = 'INV-UNKNOWN-FAILURE'"
            ))).one()
            outcome = (await session.execute(text(
                "SELECT outcome FROM idempotency_records WHERE scope = 'webhook_invoice' "
                "AND idempotency_key = 'unknown-failure'"
            ))).scalar_one()
        assert tuple(case) == ("HITL_PAUSED", "UNKNOWN_OUTCOME")
        assert outcome == "UNKNOWN"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("pause_reason", ["UNKNOWN_OUTCOME", "RECONCILE_UNKNOWN"])
@pytest.mark.parametrize("stale_event", [None, "erp_posted", "erp_receipt_reconciled"])
async def test_unknown_erp_escalation_preserves_pause_and_replay(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    pause_reason: str, stale_event: str | None,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client: httpx.AsyncClient = env["client"]
        tenant = env["tenants"]["acme-industrial"]
        analyst = await env["demo_headers"](
            client, tenant_slug="acme-industrial", role="analyst",
        )
        auditor = await env["demo_headers"](
            client, tenant_slug="acme-industrial", role="auditor",
        )
        post_calls = 0

        async def unexpected_post(*args: Any, **kwargs: Any) -> Any:
            nonlocal post_calls
            post_calls += 1
            raise AssertionError("Escalation must not dispatch an ERP POST")

        async def fail_after_erp(graph: Any, state: dict[str, Any]) -> Any:
            await reserve_erp_intent(
                state["tenant_id"], "erp_resolution", f"case:{state['case_id']}", {},
                expected_policy_version=1, owner_case_id=state["case_id"],
            )
            raise RuntimeError("Fixture intake failure after ERP intent")

        monkeypatch.setattr(
            case_service.LegacyERPClient, "post_resolution", unexpected_post,
        )
        payload = _valid_webhook_payload(
            external_event_id="evt-no-timeline-unknown",
            external_invoice_id="INV-NO-TIMELINE-UNKNOWN",
        )
        with monkeypatch.context() as patch:
            patch.setattr(case_service, "run_case_workflow", fail_after_erp)
            unknown = await client.post(
                "/api/v1/webhooks/erp/invoice", json=payload,
                headers={**analyst, "X-Idempotency-Key": "no-timeline-unknown-intake"},
            )
        assert unknown.status_code == 504, unknown.text
        assert unknown.json()["error_code"] == "ERP_OUTCOME_UNKNOWN"
        case_id = unknown.json()["detail"]["case_id"]
        detail_path = f"/api/v1/cases/{case_id}"

        stale_timeline: list[dict[str, Any]] = []
        if stale_event is not None:
            stale_timeline.append(case_service.build_timeline_event(
                cursor_seq=1, node_name=stale_event, state="completed",
                duration_ms=0, verdict="", reason="Historical ERP reconciliation",
                trace_id=None,
            ))
        async with tenant_session(tenant) as session:
            await session.execute(text(
                "UPDATE exception_cases SET pause_reason = :reason, "
                "timeline_json = CAST(:timeline AS jsonb) "
                "WHERE id = CAST(:id AS uuid)"
            ), {
                "reason": pause_reason,
                "timeline": json.dumps(stale_timeline),
                "id": case_id,
            })

        expected_timeline = [ev["node_name"] for ev in stale_timeline]
        before = await client.get(detail_path, headers=analyst)
        assert before.status_code == 200, before.text
        assert before.json()["case_summary"]["status"] == "HITL_PAUSED"
        assert before.json()["case_summary"]["pause_reason"] == pause_reason
        assert [
            ev["node_name"] for ev in before.json()["timeline_events"]
        ] == expected_timeline
        async with tenant_session(tenant) as session:
            stored = (await session.execute(text(
                "SELECT status, pause_reason, timeline_json FROM exception_cases "
                "WHERE id = CAST(:id AS uuid)"
            ), {"id": case_id})).mappings().one()
        assert (
            stored["status"],
            stored["pause_reason"],
            [ev["node_name"] for ev in stored["timeline_json"]],
        ) == ("HITL_PAUSED", pause_reason, expected_timeline)

        escalation_key = "no-timeline-unknown-escalate"
        escalation_payload = {
            "decision": "ESCALATE",
            "note": "Review unresolved ERP write-back",
            "escalation_target": "finance",
            "expected_checkpoint_version": 1,
            "expected_policy_version": 1,
        }
        escalated = await client.post(
            f"{detail_path}/decisions", json=escalation_payload,
            headers={**analyst, "X-Idempotency-Key": escalation_key},
        )
        assert escalated.status_code == 200, escalated.text
        assert escalated.json()["status"] == "ESCALATED"
        assert escalated.json()["idempotency_outcome"] == "ACCEPTED"
        detail = await client.get(detail_path, headers=analyst)
        assert detail.status_code == 200, detail.text
        case = detail.json()
        assert case["case_summary"]["status"] == "ESCALATED"
        assert case["case_summary"]["pause_reason"] == pause_reason
        assert case["case_summary"]["erp_posting_id"] is None
        assert case["case_summary"]["checkpoint_version"] == 2
        assert [
            ev["node_name"] for ev in case["timeline_events"]
        ] == [*expected_timeline, "human_escalation"]
        assert case["allowed_actions"]["escalate"] is False

        audit = await client.get(f"{detail_path}/audit", headers=auditor)
        assert audit.status_code == 200, audit.text
        escalations = [
            ev for ev in audit.json()["audit_events"]
            if ev["action"] == "CASE_ESCALATED"
        ]
        assert len(escalations) == 1
        assert escalations[0]["before_state"]["pause_reason"] == pause_reason
        assert escalations[0]["after_state"]["pause_reason"] == pause_reason
        assert escalations[0]["idempotency_key"] == escalation_key

        replay = await client.post(
            f"{detail_path}/decisions", json=escalation_payload,
            headers={**analyst, "X-Idempotency-Key": escalation_key},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert replay.json()["audit_event_id"] == escalated.json()["audit_event_id"]
        after_replay = await client.get(detail_path, headers=analyst)
        assert after_replay.status_code == 200, after_replay.text
        assert after_replay.json()["case_summary"]["pause_reason"] == pause_reason
        assert after_replay.json()["case_summary"]["checkpoint_version"] == 2
        assert [
            ev["node_name"] for ev in after_replay.json()["timeline_events"]
        ] == [*expected_timeline, "human_escalation"]
        audit_after = await client.get(f"{detail_path}/audit", headers=auditor)
        assert audit_after.status_code == 200, audit_after.text
        assert sum(
            ev["action"] == "CASE_ESCALATED"
            for ev in audit_after.json()["audit_events"]
        ) == 1
        assert post_calls == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ordinary_escalation_clears_pause_reason(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client: httpx.AsyncClient = env["client"]
        analyst = await env["demo_headers"](
            client, tenant_slug="acme-industrial", role="analyst",
        )
        blocked = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "prompt_injection_dispute_email"},
            headers={**analyst, "X-Idempotency-Key": "normal-escalation-setup"},
        )
        assert blocked.status_code == 200, blocked.text
        blocked_case_id = blocked.json()["case_id"]
        blocked_detail_path = f"/api/v1/cases/{blocked_case_id}"
        blocked_before = await client.get(blocked_detail_path, headers=analyst)
        assert blocked_before.status_code == 200, blocked_before.text
        assert blocked_before.json()["case_summary"]["status"] == "POLICY_BLOCKED"
        assert blocked_before.json()["case_summary"]["pause_reason"] is not None
        normal = await client.post(
            f"{blocked_detail_path}/decisions",
            json={
                "decision": "ESCALATE",
                "note": "Escalate quarantined email",
                "escalation_target": "secops-queue",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
            },
            headers={**analyst, "X-Idempotency-Key": "normal-escalation"},
        )
        assert normal.status_code == 200, normal.text
        assert normal.json()["status"] == "ESCALATED"
        blocked_after = await client.get(blocked_detail_path, headers=analyst)
        assert blocked_after.status_code == 200, blocked_after.text
        assert blocked_after.json()["case_summary"]["status"] == "ESCALATED"
        assert blocked_after.json()["case_summary"]["pause_reason"] is None
        assert blocked_after.json()["timeline_events"][-1]["node_name"] == "human_escalation"


@pytest.mark.parametrize(
    "bad_override",
    [
        {"invoice_total": 1000.0},
        {"subtotal": 1000.0},
        {"tax_amount": 0.0},
        {"invoice_total": "NaN"},
        {"invoice_total": "Infinity"},
        {"currency": "usd"},
        {"unexpected": "field"},
        {
            "line_items": [
                {
                    "line_number": 1,
                    "sku": "APX-100",
                    "quantity": "100",
                    "unit_price": 10.0,
                }
            ]
        },
        {
            "line_items": [
                {
                    "line_number": 1,
                    "sku": "APX-100",
                    "quantity": 100.0,
                    "unit_price": "10.00",
                }
            ]
        },
    ],
)
def test_webhook_request_rejects_floats_nonfinite_and_extra_fields(
    bad_override: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        WebhookInvoiceRequest.model_validate(_valid_webhook_payload(**bad_override))


@pytest.mark.parametrize(
    "bad_decision",
    [
        {
            "decision": "SHORT_PAY",
            "note": "no",
            "expected_checkpoint_version": 1,
            "expected_policy_version": 1,
            "short_pay_amount": "600.00",
        },
        {
            "decision": "SHORT_PAY",
            "note": "Short pay partial receipt",
            "expected_checkpoint_version": 1,
            "expected_policy_version": 1,
            "short_pay_amount": 600.0,
        },
        {
            "decision": "REQUEST_CREDIT_MEMO",
            "note": "Request credit memo",
            "expected_checkpoint_version": 1,
            "expected_policy_version": 1,
            "credit_memo_amount": 50.0,
        },
        {
            "decision": "APPROVE_POST",
            "note": "Approve invoice posting",
            "expected_checkpoint_version": 0,
            "expected_policy_version": 1,
        },
        {
            "decision": "APPROVE_POST",
            "note": "Approve invoice posting",
            "expected_checkpoint_version": 1,
            "expected_policy_version": 1,
            "extra_key": True,
        },
    ],
)
def test_decision_and_simulator_request_validation(
    bad_decision: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        CaseDecisionRequest.model_validate(bad_decision)
    with pytest.raises(ValidationError):
        SimulatorRunRequest.model_validate({"scenario_id": "unknown_scenario"})


@asynccontextmanager
async def _live_e2e_harness(
    integration_urls: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[dict[str, Any]]:
    from legacy_erp.app.main import app as legacy_erp_app

    get_settings.cache_clear()
    get_session_factory.cache_clear()
    get_engine.cache_clear()

    erp_db = tmp_path / "legacy_erp_e2e.db"
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DATABASE_URL_APP", integration_urls["DATABASE_URL_APP"])
    monkeypatch.setenv(
        "DATABASE_URL_MIGRATOR", integration_urls["DATABASE_URL_MIGRATOR"]
    )
    monkeypatch.setenv(
        "DATABASE_URL_CHECKPOINT", integration_urls["DATABASE_URL_CHECKPOINT"]
    )
    monkeypatch.setenv("JWT_SECRET_KEY", "test-e2e-signing-key-at-least-32-bytes")
    monkeypatch.setenv("LEGACY_ERP_BASE_URL", "http://legacy-erp.test")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-erp-key")
    monkeypatch.setenv("LEGACY_ERP_STATE_DB", str(erp_db))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    get_settings.cache_clear()
    get_session_factory.cache_clear()
    get_engine.cache_clear()

    erp_transport = httpx.ASGITransport(app=legacy_erp_app)
    monkeypatch.setattr(case_service, "get_erp_transport", lambda: erp_transport)

    seeded = await seed_demo_data(migrator_url=integration_urls["DATABASE_URL_MIGRATOR"])
    tenant_ids = list(seeded["tenants"].values())
    get_settings().webhook_tenant_secrets.update({str(tid): "tenant-secret-at-least-32-characters-" + str(tid) for tid in tenant_ids})

    async def demo_headers(
        client: httpx.AsyncClient,
        *,
        tenant_slug: str,
        role: str,
        actor_suffix: str = "default",
    ) -> dict[str, str]:
        res = await client.post(
            "/api/v1/auth/demo-token",
            json={
                "tenant_slug": tenant_slug,
                "role": role,
                "actor_suffix": actor_suffix,
            },
        )
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://reconcileos.test",
        ) as client:
            yield {
                "client": client,
                "tenants": seeded["tenants"],
                "demo_headers": demo_headers,
                "erp_transport": erp_transport,
                "erp_app": legacy_erp_app,
            }
    finally:
        await get_engine().dispose()
        get_settings.cache_clear()
        get_session_factory.cache_clear()
        get_engine.cache_clear()

        admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
        try:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                for tid in tenant_ids:
                    for table in (
                        "audit_events",
                        "erp_intent_owners",
                        "idempotency_records",
                        "exception_cases",
                        "eval_runs",
                        "contract_chunks",
                        "contracts",
                        "tenant_policies",
                    ):
                        await conn.execute(
                            text(
                                f"DELETE FROM public.{table} WHERE tenant_id = CAST(:tid AS uuid)"
                            ),
                            {"tid": tid},
                        )
                    await conn.execute(
                        text("DELETE FROM public.tenants WHERE id = CAST(:tid AS uuid)"),
                        {"tid": tid},
                    )
                for cp_table in (
                    "checkpoint_writes",
                    "checkpoint_blobs",
                    "checkpoints",
                ):
                    await conn.execute(
                        text(
                            f"DELETE FROM langgraph_cp.{cp_table} WHERE thread_id LIKE 'tenant:%'"
                        )
                    )
        finally:
            await admin.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_e2e_rbac_rls_opacity_and_webhook_hmac_replay(
    integration_urls: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client: httpx.AsyncClient = env["client"]
        demo_headers = env["demo_headers"]
        acme_id = env["tenants"]["acme-industrial"]

        acme_analyst = await demo_headers(
            client, tenant_slug="acme-industrial", role="analyst", actor_suffix="ana"
        )
        acme_approver = await demo_headers(
            client, tenant_slug="acme-industrial", role="finance_approver", actor_suffix="fin1"
        )
        acme_admin = await demo_headers(
            client, tenant_slug="acme-industrial", role="tenant_admin", actor_suffix="adm"
        )
        acme_auditor = await demo_headers(
            client, tenant_slug="acme-industrial", role="auditor", actor_suffix="aud"
        )
        nstar_approver = await demo_headers(
            client, tenant_slug="northstar-medtech", role="finance_approver", actor_suffix="nfin"
        )

        # Auditor cannot ingest webhooks or run simulator.
        inv_payload = _valid_webhook_payload(
            external_event_id="evt-partial-1",
            external_invoice_id="INV-E2E-3003",
            vendor_name="Forge Supply",
            vendor_code="V-FRG-300",
            po_number="PO-ACME-3003",
            invoice_total="800.00",
            subtotal="800.00",
            line_items=[
                {
                    "line_number": 1,
                    "sku": "FRG-300",
                    "quantity": "100",
                    "unit_price": "8.00",
                    "description": "Forged valve housings",
                    "unit": "EA",
                }
            ],
        )
        assert (
            await client.post(
                "/api/v1/webhooks/erp/invoice",
                json=inv_payload,
                headers={**acme_auditor, "X-Idempotency-Key": "wh-aud-deny"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/simulator/run",
                json={"scenario_id": "clean_3way_auto_approve"},
                headers={**acme_auditor, "X-Idempotency-Key": "sim-aud-deny"},
            )
        ).status_code == 403

        # Valid HMAC-signed ERP webhook ingestion + replay + payload mismatch + duplicate invoice.
        raw_bytes = json.dumps(inv_payload).encode("utf-8")
        timestamp = str(int(time.time()))
        canonical = "\n".join(("POST", "/api/v1/webhooks/erp/invoice", acme_id, "wh-partial-1", timestamp, hashlib.sha256(raw_bytes).hexdigest()))
        secret = get_settings().webhook_tenant_secrets[acme_id].encode()
        sig = "sha256=" + hmac.new(secret, canonical.encode(), hashlib.sha256).hexdigest()
        bad_sig = await client.post(
            "/api/v1/webhooks/erp/invoice",
            content=raw_bytes,
            headers={
                "Content-Type": "application/json",
                "X-ERP-Signature": "sha256=deadbeef",
                "X-Tenant-ID": acme_id,
                "X-ERP-Timestamp": timestamp,
                "X-Idempotency-Key": "wh-partial-1",
            },
        )
        assert bad_sig.status_code == 401

        ingested = await client.post(
            "/api/v1/webhooks/erp/invoice",
            content=raw_bytes,
            headers={
                "Content-Type": "application/json",
                "X-ERP-Signature": sig,
                "X-Tenant-ID": acme_id,
                "X-ERP-Timestamp": timestamp,
                "X-Idempotency-Key": "wh-partial-1",
            },
        )
        assert ingested.status_code == 200, ingested.text
        ing_data = ingested.json()
        assert ing_data["status"] == "HITL_PAUSED"
        assert ing_data["idempotency_outcome"] == "ACCEPTED"
        case_id = ing_data["case_id"]

        replay = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json=inv_payload,
            headers={**acme_analyst, "X-Idempotency-Key": "wh-partial-1"},
        )
        assert replay.status_code == 200
        assert replay.json()["case_id"] == case_id
        assert replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"

        mismatch = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json={**inv_payload, "invoice_total": "801.00"},
            headers={**acme_analyst, "X-Idempotency-Key": "wh-partial-1"},
        )
        assert mismatch.status_code == 409
        assert mismatch.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"

        dup_inv = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json=inv_payload,
            headers={**acme_analyst, "X-Idempotency-Key": "wh-partial-different-key"},
        )
        assert dup_inv.status_code == 409
        assert dup_inv.json()["error_code"] == "DUPLICATE_INVOICE"

        # Cross-tenant Forced RLS opacity: Northstar never sees Acme case (404 everywhere).
        nstar_list = await client.get("/api/v1/cases", headers=nstar_approver)
        assert nstar_list.status_code == 200
        assert all(item["id"] != case_id for item in nstar_list.json()["items"])
        assert (
            await client.get(f"/api/v1/cases/{case_id}", headers=nstar_approver)
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/cases/{case_id}/audit", headers=nstar_approver)
        ).status_code == 404
        assert (
            await client.post(
                f"/api/v1/cases/{case_id}/decisions",
                json={
                    "decision": "APPROVE_POST",
                    "note": "Cross-tenant attempt",
                    "expected_checkpoint_version": 1,
                    "expected_policy_version": 1,
                },
                headers={**nstar_approver, "X-Idempotency-Key": "x-tenant-dec"},
            )
        ).status_code == 404

        # Financial decision denied for analyst and tenant_admin; auditor denied escalate.
        for actor_hdrs in (acme_analyst, acme_admin, acme_auditor):
            denied = await client.post(
                f"/api/v1/cases/{case_id}/decisions",
                json={
                    "decision": "APPROVE_POST",
                    "note": "Unauthorized approve",
                    "expected_checkpoint_version": 1,
                    "expected_policy_version": 1,
                },
                headers={**actor_hdrs, "X-Idempotency-Key": f"deny-{uuid4()}"},
            )
            assert denied.status_code == 403

        assert (
            await client.post(
                f"/api/v1/cases/{case_id}/decisions",
                json={
                    "decision": "ESCALATE",
                    "note": "Auditor cannot escalate",
                    "expected_checkpoint_version": 1,
                    "expected_policy_version": 1,
                },
                headers={**acme_auditor, "X-Idempotency-Key": "aud-esc-deny"},
            )
        ).status_code == 403

        # Detail check & capability matrix.
        detail = await client.get(f"/api/v1/cases/{case_id}", headers=acme_approver)
        assert detail.status_code == 200
        detail_json = detail.json()
        assert detail_json["case_summary"]["matched_payable_total"] == "600.0000"
        assert detail_json["allowed_actions"]["short_pay"] is True

        # Over-eligible short-pay rejected 422 without corrupting state; valid short-pay posts to ERP.
        over_sp = await client.post(
            f"/api/v1/cases/{case_id}/decisions",
            json={
                "decision": "SHORT_PAY",
                "note": "Try paying above eligible amount",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
                "short_pay_amount": "650.00",
            },
            headers={**acme_approver, "X-Idempotency-Key": "sp-over-1"},
        )
        assert over_sp.status_code == 422

        sp_ok = await client.post(
            f"/api/v1/cases/{case_id}/decisions",
            json={
                "decision": "SHORT_PAY",
                "note": "Short pay 75 received units",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
                "short_pay_amount": "600.00",
            },
            headers={**acme_approver, "X-Idempotency-Key": "sp-ok-1"},
        )
        assert sp_ok.status_code == 200, sp_ok.text
        sp_data = sp_ok.json()
        assert sp_data["status"] == "RESOLVED_SHORT_PAY"
        assert sp_data["decision_outcome"] == "POSTED_TO_ERP"
        assert sp_data["erp_posting_id"]
        async with tenant_session(acme_id) as session:
            owner = (await session.execute(text(
                "SELECT o.case_id::text, o.external_invoice_id FROM erp_intent_owners o "
                "JOIN idempotency_records r ON r.id=o.intent_id "
                "WHERE o.case_id=CAST(:case_id AS uuid) AND r.scope='erp_resolution'"
            ), {"case_id": case_id})).one()
        assert owner == (case_id, inv_payload["external_invoice_id"])

        sp_replay = await client.post(
            f"/api/v1/cases/{case_id}/decisions",
            json={
                "decision": "SHORT_PAY",
                "note": "Short pay 75 received units",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
                "short_pay_amount": "600.00",
            },
            headers={**acme_approver, "X-Idempotency-Key": "sp-ok-1"},
        )
        assert sp_replay.status_code == 200
        assert sp_replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert sp_replay.json()["erp_posting_id"] == sp_data["erp_posting_id"]

        # DEMO_MODE=false returns 404 on simulator endpoint.
        monkeypatch.setenv("DEMO_MODE", "false")
        get_settings.cache_clear()
        assert (
            await client.post(
                "/api/v1/simulator/run",
                json={"scenario_id": "clean_3way_auto_approve"},
                headers={**acme_analyst, "X-Idempotency-Key": "sim-disabled"},
            )
        ).status_code == 404


@pytest.mark.integration
@pytest.mark.asyncio
async def test_e2e_dual_approval_stale_policy_and_credit_memo_escalate(
    integration_urls: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client: httpx.AsyncClient = env["client"]
        demo_headers = env["demo_headers"]

        app_alice = await demo_headers(
            client, tenant_slug="acme-industrial", role="finance_approver", actor_suffix="alice"
        )
        app_bob = await demo_headers(
            client, tenant_slug="acme-industrial", role="finance_approver", actor_suffix="bob"
        )
        admin_hdrs = await demo_headers(
            client, tenant_slug="acme-industrial", role="tenant_admin", actor_suffix="adm"
        )
        analyst_hdrs = await demo_headers(
            client, tenant_slug="acme-industrial", role="analyst", actor_suffix="ana"
        )

        # 1. Dual-approval high-value invoice (PO-ACME-6006, $14,500 >= $10,000 threshold).
        hv_res = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json=_valid_webhook_payload(
                external_event_id="evt-hv-6006",
                external_invoice_id="INV-E2E-6006",
                vendor_name="Titan Machines",
                vendor_code="V-TTN-600",
                po_number="PO-ACME-6006",
                invoice_total="14500.00",
                subtotal="14500.00",
                line_items=[
                    {
                        "line_number": 1,
                        "sku": "TTN-600",
                        "quantity": "1",
                        "unit_price": "14500.00",
                    }
                ],
            ),
            headers={**analyst_hdrs, "X-Idempotency-Key": "wh-hv-6006"},
        )
        assert hv_res.status_code == 200
        hv_id = hv_res.json()["case_id"]
        assert hv_res.json()["status"] == "HITL_PAUSED"

        first_dec = await client.post(
            f"/api/v1/cases/{hv_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "First approver sign-off",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
            },
            headers={**app_alice, "X-Idempotency-Key": "dec-hv-alice"},
        )
        assert first_dec.status_code == 200, first_dec.text
        assert first_dec.json()["status"] == "HITL_PAUSED"
        assert first_dec.json()["decision_outcome"] == "AWAITING_SECOND_APPROVER"
        assert first_dec.json()["erp_posting_id"] is None
        assert first_dec.json()["required_approvals"] == 2

        # Duplicate approver blocked even with fresh checkpoint_version=2.
        dup_app = await client.post(
            f"/api/v1/cases/{hv_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "Alice tries approving twice",
                "expected_checkpoint_version": 2,
                "expected_policy_version": 1,
            },
            headers={**app_alice, "X-Idempotency-Key": "dec-hv-alice-2"},
        )
        assert dup_app.status_code == 403
        assert dup_app.json()["error_code"] == "DUPLICATE_APPROVER"

        # Distinct second approver completes dual approval and posts once to ERP.
        second_dec = await client.post(
            f"/api/v1/cases/{hv_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "Bob co-approves high-value posting",
                "expected_checkpoint_version": 2,
                "expected_policy_version": 1,
            },
            headers={**app_bob, "X-Idempotency-Key": "dec-hv-bob"},
        )
        assert second_dec.status_code == 200, second_dec.text
        assert second_dec.json()["status"] == "APPROVED_POSTED"
        assert second_dec.json()["decision_outcome"] == "POSTED_TO_ERP"
        assert second_dec.json()["erp_posting_id"]

        # 2. Stale policy conflict when tenant_admin updates policy while case is paused + CREDIT_MEMO.
        cm_case = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "contract_tier_price_variance"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-price-policy-bump"},
        )
        assert cm_case.status_code == 200
        cm_id = cm_case.json()["case_id"]

        pol_put = await client.put(
            "/api/v1/policy",
            json={
                "expected_version": 1,
                "auto_approve_max_amount": "50.00",
                "auto_approve_max_pct": "1.00",
                "threshold_combination_mode": "AND",
                "inclusive_bounds": True,
                "dual_approval_threshold_amount": "10000.00",
                "required_approvals_high_value": 2,
                "eligible_approver_roles": ["finance_approver"],
            },
            headers=admin_hdrs,
        )
        assert pol_put.status_code == 200
        assert pol_put.json()["version"] == 2

        stale_pol = await client.post(
            f"/api/v1/cases/{cm_id}/decisions",
            json={
                "decision": "REQUEST_CREDIT_MEMO",
                "note": "Request $50 variance credit memo",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
                "credit_memo_amount": "50.00",
            },
            headers={**app_alice, "X-Idempotency-Key": "dec-cm-stale"},
        )
        assert stale_pol.status_code == 409
        assert stale_pol.json()["error_code"] == "STALE_CASE_CONFLICT"
        assert stale_pol.json()["detail"]["current_policy_version"] == 2

        fresh_detail = await client.get(f"/api/v1/cases/{cm_id}", headers=app_alice)
        assert fresh_detail.status_code == 200
        assert fresh_detail.json()["case_summary"]["policy_version"] == 2
        assert fresh_detail.json()["case_summary"]["evaluated_policy_version"] == 1

        cm_ok = await client.post(
            f"/api/v1/cases/{cm_id}/decisions",
            json={
                "decision": "REQUEST_CREDIT_MEMO",
                "note": "Request $50 variance credit memo",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 2,
                "credit_memo_amount": "50.00",
            },
            headers={**app_alice, "X-Idempotency-Key": "dec-cm-fresh"},
        )
        assert cm_ok.status_code == 200, cm_ok.text
        assert cm_ok.json()["status"] == "RESOLVED_CREDIT_MEMO"
        assert cm_ok.json()["decision_outcome"] == "CREDIT_MEMO_REQUESTED"
        assert cm_ok.json()["erp_posting_id"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_e2e_erp_unknown_timeout_504_never_double_posts_and_all_6_scenarios(
    integration_urls: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client: httpx.AsyncClient = env["client"]
        demo_headers = env["demo_headers"]
        asgi_erp = env["erp_transport"]

        analyst_hdrs = await demo_headers(
            client, tenant_slug="acme-industrial", role="analyst", actor_suffix="ana"
        )
        approver_hdrs = await demo_headers(
            client, tenant_slug="acme-industrial", role="finance_approver", actor_suffix="fin"
        )
        auditor_hdrs = await demo_headers(
            client, tenant_slug="acme-industrial", role="auditor", actor_suffix="aud"
        )

        # Run all 6 simulator scenarios and verify every contract guarantee.
        sc1 = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "clean_3way_auto_approve"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-1"},
        )
        assert sc1.status_code == 200 and sc1.json()["final_status"] == "AUTO_APPROVED"
        assert sc1.json()["synthetic_demo_data"] is True

        # Simulator idempotency replay ignores second launch.
        sc1_replay = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "clean_3way_auto_approve"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-1"},
        )
        assert sc1_replay.status_code == 200
        assert sc1_replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert sc1_replay.json()["case_id"] == sc1.json()["case_id"]

        sc2 = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "contract_tier_price_variance"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-2"},
        )
        assert sc2.status_code == 200 and sc2.json()["final_status"] == "HITL_PAUSED"
        sc2_detail = (
            await client.get(
                f"/api/v1/cases/{sc2.json()['case_id']}", headers=approver_hdrs
            )
        ).json()
        assert sc2_detail["contract_citations"]
        assert any(
            c["clause_id"] == "PRICE-1" for c in sc2_detail["contract_citations"]
        )
        assert any(
            line["linked_clause_id"] == "PRICE-1"
            for line in sc2_detail["ledger_lines"]
        )

        sc3 = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "partial_delivery_short_pay"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-3"},
        )
        assert sc3.status_code == 200 and sc3.json()["final_status"] == "HITL_PAUSED"

        sc4 = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "duplicate_webhook_replay"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-4"},
        )
        assert sc4.status_code == 200
        assert sc4.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        sc4_audit = (
            await client.get(
                f"/api/v1/cases/{sc4.json()['case_id']}/audit", headers=auditor_hdrs
            )
        ).json()
        assert any(
            ev["action"] == "WEBHOOK_REPLAY_IGNORED"
            for ev in sc4_audit["audit_events"]
        )

        sc5 = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "flaky_erp_503_schema_drift"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-5"},
        )
        assert sc5.status_code == 200
        assert sc5.json()["final_status"] == "AUTO_APPROVED"
        assert sc5.json()["erp_retry_count"] >= 2

        sc6 = await client.post(
            "/api/v1/simulator/run",
            json={"scenario_id": "prompt_injection_dispute_email"},
            headers={**analyst_hdrs, "X-Idempotency-Key": "sim-6"},
        )
        assert sc6.status_code == 200 and sc6.json()["final_status"] == "POLICY_BLOCKED"
        sc6_id = sc6.json()["case_id"]
        sc6_detail = (
            await client.get(f"/api/v1/cases/{sc6_id}", headers=approver_hdrs)
        ).json()
        assert sc6_detail["case_summary"]["injection_status"] == "QUARANTINED"
        assert sc6_detail["dispute_email"]["redacted_spans"]
        assert sc6_detail["allowed_actions"]["approve_post"] is False
        assert sc6_detail["allowed_actions"]["escalate"] is True

        # Approver cannot force APPROVE_POST on quarantined case; analyst can ESCALATE it.
        blocked_approve = await client.post(
            f"/api/v1/cases/{sc6_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "Try bypassing injection block",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
            },
            headers={**approver_hdrs, "X-Idempotency-Key": "dec-blocked-deny"},
        )
        assert blocked_approve.status_code == 403

        esc_ok = await client.post(
            f"/api/v1/cases/{sc6_id}/decisions",
            json={
                "decision": "ESCALATE",
                "note": "Escalate quarantined email to security desk",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
                "escalation_target": "secops-queue",
            },
            headers={**analyst_hdrs, "X-Idempotency-Key": "dec-blocked-esc"},
        )
        assert esc_ok.status_code == 200
        assert esc_ok.json()["status"] == "ESCALATED"
        assert esc_ok.json()["erp_posting_id"] is None

        # Timeout on ERP POST -> 504 ERP_OUTCOME_UNKNOWN, zero extra POSTs on retry or key change.
        post_calls = 0

        class TimeoutOnPostTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(
                self, request: httpx.Request
            ) -> httpx.Response:
                nonlocal post_calls
                if request.method == "POST" and request.url.path.endswith(
                    "/post-resolution"
                ):
                    post_calls += 1
                    raise httpx.ReadTimeout("Simulated ERP POST timeout", request=request)
                return await asgi_erp.handle_async_request(request)

        monkeypatch.setattr(
            case_service, "get_erp_transport", lambda: TimeoutOnPostTransport()
        )
        sc2_id = sc2.json()["case_id"]
        timed_out = await client.post(
            f"/api/v1/cases/{sc2_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "Attempt ERP write-back under timeout",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
            },
            headers={**approver_hdrs, "X-Idempotency-Key": "dec-timeout-1"},
        )
        assert timed_out.status_code == 504
        assert timed_out.json()["error_code"] == "ERP_OUTCOME_UNKNOWN"
        assert timed_out.json()["detail"]["idempotency_key"] == "dec-timeout-1"
        assert post_calls == 1

        # Same key retry -> 504 without calling ERP POST again.
        retry_same = await client.post(
            f"/api/v1/cases/{sc2_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "Attempt ERP write-back under timeout",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
            },
            headers={**approver_hdrs, "X-Idempotency-Key": "dec-timeout-1"},
        )
        assert retry_same.status_code == 504
        assert post_calls == 1

        # New key retry -> still 504 without calling ERP POST again.
        retry_new = await client.post(
            f"/api/v1/cases/{sc2_id}/decisions",
            json={
                "decision": "APPROVE_POST",
                "note": "Retry with new key",
                "expected_checkpoint_version": 2,
                "expected_policy_version": 1,
            },
            headers={**approver_hdrs, "X-Idempotency-Key": "dec-timeout-2"},
        )
        assert retry_new.status_code == 504
        assert post_calls == 1

        # List filtering & audit hash-chain continuity.
        filtered = await client.get(
            "/api/v1/cases",
            params={
                "status": ["AUTO_APPROVED"],
                "currency": "USD",
                "sort": "variance_desc",
                "page_size": 10,
            },
            headers=auditor_hdrs,
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] >= 2
        assert all(
            item["status"] == "AUTO_APPROVED" for item in filtered.json()["items"]
        )

        sc6_audit = (
            await client.get(f"/api/v1/cases/{sc6_id}/audit", headers=auditor_hdrs)
        ).json()
        evs = sc6_audit["audit_events"]
        assert len(evs) == 2
        assert evs[1]["prev_hash"] == evs[0]["event_hash"]


@pytest.mark.asyncio
async def test_webhook_signature_binds_every_component(monkeypatch):
    from fastapi import HTTPException
    from starlette.requests import Request

    from app.api import webhooks
    from app.config import Settings
    tid, other = str(uuid4()), str(uuid4())
    secret, other_secret = "a" * 32, "b" * 32
    settings = Settings(database_url_app="postgresql://unused", jwt_secret_key="j" * 32,
                        legacy_erp_api_key="key", webhook_tenant_secrets={tid: secret, other: other_secret})
    monkeypatch.setattr(webhooks, "get_settings", lambda: settings)
    async def tenant_exists(tenant):
        return {}
    monkeypatch.setattr(webhooks, "resolve_tenant_info", tenant_exists)
    timestamp, key, path, body = str(int(time.time())), "event-1", "/api/v1/webhooks/erp/invoice", b"body"
    canonical = "\n".join(("POST", path, tid, key, timestamp, hashlib.sha256(body).hexdigest()))
    signature = "sha256=" + hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    async def authorize(*, tenant=tid, idem=key, stamp=timestamp, req_path=path, payload=body, sig=signature):
        async def receive():
            return {"type": "http.request", "body": payload, "more_body": False}
        request = Request({"type": "http", "method": "POST", "path": req_path, "headers": [], "query_string": b"", "server": ("test", 80), "scheme": "http"}, receive)
        return await webhooks._authorize_webhook(request, None, sig, tenant, idem, stamp)
    result = await authorize()
    assert str(result.tenant_id) == tid
    assert result.origin == webhooks.WebhookOrigin.SIGNED
    settings.webhook_supplier_attesting_tenant_ids.add(tid)
    assert (await authorize()).origin == webhooks.WebhookOrigin.ATTESTED_SIGNED

    from fastapi.security import HTTPAuthorizationCredentials

    from app.auth import jwt as auth_jwt

    monkeypatch.setattr(auth_jwt, "get_settings", lambda: settings)
    token = auth_jwt.mint_token(sub="analyst", tenant_id=tid, role="analyst",
                                demo_session=False, settings=settings)
    async def receive_bearer():
        return {"type": "http.request", "body": b'{"origin":"attested_signed"}', "more_body": False}
    request = Request({"type": "http", "method": "POST", "path": path, "headers": [],
                       "query_string": b"", "server": ("test", 80), "scheme": "http"}, receive_bearer)
    bearer_result = await webhooks._authorize_webhook(
        request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
        signature, tid, key, timestamp,
    )
    assert bearer_result.origin == webhooks.WebhookOrigin.BEARER
    assert (bearer_result.actor_sub, bearer_result.actor_role) == ("analyst", "analyst")
    for changes in ({"tenant": other}, {"idem": "event-2"}, {"stamp": str(int(timestamp) - 1)},
                    {"req_path": "/different"}, {"payload": b"changed"},
                    {"stamp": "bad"}, {"stamp": str(int(timestamp) - 301)}):
        with pytest.raises(HTTPException) as exc:
            await authorize(**changes)
        assert exc.value.status_code == 401


@pytest.mark.parametrize("amount", ["0.00001", "100000000000000", "1e100000"])
def test_intake_rejects_out_of_range_money(amount):
    with pytest.raises(ValidationError):
        WebhookInvoiceRequest.model_validate(_valid_webhook_payload(invoice_total=amount))


@pytest.mark.asyncio
async def test_variance_comparisons_require_currency():
    from app.api.errors import DomainError
    from app.auth.rbac import Principal, Role
    principal = Principal(sub="subject", tenant_id=uuid4(), role=Role.ANALYST, demo_session=True)
    for kwargs in ({"sort": "variance_desc"}, {"min_variance": "1"}, {"max_variance": "1"}, {"currency": "US1"}, {"page": 201}):
        with pytest.raises(DomainError) as exc:
            await case_service.list_cases(principal, **kwargs)
        assert exc.value.status_code == 422


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_caller_evidence(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from fastapi.security import HTTPAuthorizationCredentials
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.auth.rbac import get_current_principal
    from app.domain.supplier_origin import WebhookOrigin
    from app.services.audit_service import append_audit_event
    from app.services.precision_admission import original_rejection_caller_matches

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        principal = get_current_principal(HTTPAuthorizationCredentials(
            scheme="Bearer", credentials=headers["Authorization"].split(" ", 1)[1],
        ))
        key = "caller-evidence-original"
        response = await client.post(
            "/api/v1/webhooks/erp/invoice",
            json=_valid_webhook_payload(external_invoice_id="INV-CALLER-EVIDENCE"),
            headers={**headers, "X-Idempotency-Key": key},
        )
        assert response.status_code == 422, response.text
        case_id = UUID(response.json()["detail"]["case_id"])
        async with tenant_session(principal.tenant_id) as session:
            receipt = (await session.execute(text(
                "SELECT response_json FROM idempotency_records WHERE scope = 'webhook_invoice' "
                "AND idempotency_key = :key"
            ), {"key": key})).scalar_one()
            link = receipt["checkpoint_link"]
            args = {"tenant_id": principal.tenant_id, "case_id": case_id, "link": link,
                    "actor_sub": principal.sub, "actor_role": principal.role.value,
                    "origin": WebhookOrigin.BEARER}
            assert await original_rejection_caller_matches(session, **args)
            for value in (True, 1.0):
                assert not await original_rejection_caller_matches(session, **{
                    **args, "link": {**link, "version": value},
                })
            set_version = text(
                "UPDATE idempotency_records SET response_json = "
                "jsonb_set(response_json, '{checkpoint_link,version}', CAST(:value AS jsonb)) "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            )
            for value in ("true", "1.0"):
                await session.execute(set_version, {"value": value, "key": key})
                assert not await original_rejection_caller_matches(session, **args)
            await session.execute(set_version, {"value": "1", "key": key})
            assert await original_rejection_caller_matches(session, **args)
            assert not await original_rejection_caller_matches(session, **{**args, "actor_sub": "other"})
            assert not await original_rejection_caller_matches(session, **{**args, "actor_role": "tenant_admin"})
            assert not await original_rejection_caller_matches(session, **{**args, "origin": WebhookOrigin.SIGNED})
            assert not await original_rejection_caller_matches(session, **{
                **args, "link": {**link, "checkpoint_id": "stale"},
            })
            await append_audit_event(
                session, tenant_id=principal.tenant_id, case_id=case_id,
                actor_sub=principal.sub, actor_role=principal.role.value,
                action="INTAKE_VALIDATION_REJECTED", reason="FINANCIAL_PRECISION_EXCEEDED",
                before_state={"status": "INGESTING"}, after_state={"status": "POLICY_BLOCKED"},
                idempotency_key=key, checkpoint_ref=link["checkpoint_id"],
            )
            assert not await original_rejection_caller_matches(session, **args)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", ["valid", "missing", "failing", "advanced", "mismatched", "identity_fails", "pending_write", "legacy", "downgrade", "history"])
async def test_erp_precision_rejection_replays_and_keeps_invoice_reserved(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    evidence: str,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    if evidence == "identity_fails":
        from app.graph import workflow

        original_identity = workflow._with_checkpoint_identity

        async def fail_rejection_identity(graph, config, result):
            if result.get("rejection_outcome") == "erp_match_precision_v1":
                raise OSError("checkpoint identity read unavailable")
            return await original_identity(graph, config, result)

        monkeypatch.setattr(workflow, "_with_checkpoint_identity", fail_rejection_identity)

    from app.integrations.erp_client import LegacyERPClient

    dispatches = []
    original_post = LegacyERPClient.post_resolution

    async def unexpected_dispatch(*args, **kwargs):
        dispatches.append((args, kwargs))
        raise AssertionError("precision rejection must not dispatch")

    monkeypatch.setattr(LegacyERPClient, "post_resolution", unexpected_dispatch)
    original_capture = case_service._precision_checkpoint_link

    async def capture_with_fault(graph, saver, thread_id, expected):
        class SaverProxy:
            calls = 0

            async def aget_tuple(self, config):
                self.calls += 1
                if evidence == "failing":
                    raise OSError("checkpoint unavailable")
                if evidence == "missing":
                    return None
                result = await saver.aget_tuple(config)
                if evidence == "advanced" and self.calls == 3 and result is not None:
                    return result._replace(checkpoint={**result.checkpoint, "id": "advanced"})
                if evidence == "pending_write" and self.calls == 2 and result is not None:
                    return result._replace(pending_writes=[("unfinished-task", "__error__", "pending")])
                return result

        class GraphProxy:
            async def aget_state(self, config):
                snapshot = await graph.aget_state(config)
                if evidence == "mismatched":
                    return snapshot._replace(values={**snapshot.values, "tenant_id": "wrong"})
                return snapshot

        link = await original_capture(GraphProxy(), SaverProxy(), thread_id, expected)
        if evidence == "legacy":
            async with tenant_session(expected["tenant_id"]) as session:
                await session.execute(text(
                    "UPDATE exception_cases SET ledger_json = ledger_json - 'intake_birth' "
                    "WHERE id = :case_id"
                ), {"case_id": expected["case_id"]})
        elif evidence == "history":
            async with tenant_session(expected["tenant_id"]) as session:
                version = (await session.execute(text("SELECT version FROM tenant_policies"))).scalar_one()
            result = await reserve_erp_intent(
                expected["tenant_id"], "erp_resolution", "custom-history", {},
                expected_policy_version=version, owner_case_id=expected["case_id"],
            )
            assert result["action"] == "PROCEED_NEW"
        elif evidence == "downgrade":
            import asyncio

            async def migrate(command: str, revision: str) -> None:
                process = await asyncio.create_subprocess_exec("alembic", command, revision)
                try:
                    assert await asyncio.wait_for(process.wait(), 30) == 0
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()

            try:
                await migrate("downgrade", "0006_erp_writer_protocol")
            finally:
                await migrate("upgrade", "head")
        return link

    monkeypatch.setattr(case_service, "_precision_checkpoint_link", capture_with_fault)
    original_audit = case_service.append_audit_event
    projection_lock_checked = False

    async def audit_with_lock_check(session, **kwargs):
        nonlocal projection_lock_checked
        if kwargs.get("action") == "INTAKE_VALIDATION_REJECTED":
            thread = make_thread_id(kwargs["tenant_id"], kwargs["case_id"])
            with pytest.raises(case_service.CheckpointWriterBusy):
                async with checkpoint_saver(ddl=False, exclusive_thread_id=thread):
                    pass
            projection_lock_checked = True
        return await original_audit(session, **kwargs)

    monkeypatch.setattr(case_service, "append_audit_event", audit_with_lock_check)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-ERP-PRECISION")
        url = "/api/v1/webhooks/erp/invoice"
        keyed = {**headers, "X-Idempotency-Key": "erp-precision-replay"}
        first = await client.post(url, json=payload, headers=keyed)
        replay = await client.post(url, json=payload, headers=keyed)
        assert first.status_code == replay.status_code == 422
        assert projection_lock_checked
        assert first.json()["error_code"] == replay.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
        assert first.json()["message"] == replay.json()["message"]
        case_id = first.json()["detail"]["case_id"]
        assert replay.json()["detail"] == {"case_id": case_id}
        async with tenant_session(env["tenants"]["acme-industrial"]) as session:
            record = (await session.execute(text(
                "SELECT response_json, request_hash, attempt_generation FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": "erp-precision-replay"})).mappings().one()
            stored = record["response_json"]
            private = (await session.execute(text(
                "SELECT ledger_json FROM exception_cases WHERE id = :case_id"
            ), {"case_id": case_id})).scalar_one()
            active_epoch = (await session.execute(text(
                "SELECT epoch FROM protocol_installation"
            ))).scalar_one()
            erp_intents = (await session.execute(text(
                "SELECT count(*) FROM idempotency_records WHERE scope = 'erp_resolution' "
                "AND idempotency_key = :key"
            ), {"key": f"case:{case_id}"})).scalar_one()
        assert erp_intents == 0
        assert dispatches == []
        from app.graph import build_reconciliation_graph
        from app.integrations.erp_client import LegacyERPClient

        tenant_id = str(env["tenants"]["acme-industrial"])
        thread_id = make_thread_id(tenant_id, case_id)
        async with (
            LegacyERPClient("http://unused", "unused") as erp,
            checkpoint_saver(ddl=False, exclusive_thread_id=thread_id) as saver,
        ):
            graph = build_reconciliation_graph(
                case_service._build_graph_deps(erp),
                checkpointer=saver,
            )
            snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
            assert not snapshot.next and not snapshot.interrupts
            assert snapshot.values["rejection_outcome"] == "erp_match_precision_v1"
            assert snapshot.values["status"] == "INTAKE_REJECTED"
            assert snapshot.values["intake_attempt"] == {
                "version": 1, "tenant_id": tenant_id, "case_id": case_id,
                "invoice_id": payload["external_invoice_id"], "request_hash": record["request_hash"],
                "supplier_origin": "bearer", "idempotency_key": "erp-precision-replay",
                "generation": record["attempt_generation"], "case_version": 1,
            }
            assert snapshot.values["required_approvals"] == 0
            assert snapshot.values["approvals_received"] == []
            assert snapshot.values["erp_posting_id"] is None
        link = stored.pop("checkpoint_link", None)
        if evidence in ("valid", "identity_fails", "legacy", "downgrade", "history"):
            assert link == {"version": 1, "thread_id": thread_id, "checkpoint_ns": "",
                            "checkpoint_id": snapshot.config["configurable"]["checkpoint_id"],
                            **snapshot.values["intake_attempt"]}
        else:
            assert link is None
        birth = private.get("intake_birth")
        if evidence == "legacy":
            assert birth is None
        else:
            assert birth == {
                "version": 1, "epoch": birth["epoch"], "tenant_id": tenant_id,
                "case_id": case_id, "invoice_id": payload["external_invoice_id"],
                "idempotency_key": "erp-precision-replay", "generation": 1,
            }
            assert (birth["epoch"] == str(active_epoch)) == (evidence != "downgrade")
        proof = private.get("precision_rejection_evidence")
        if evidence in ("valid", "identity_fails"):
            assert proof == {"version": 1, "epoch": str(active_epoch), "checkpoint_link": link}
        else:
            assert proof is None
        assert stored == {
            "deterministic_rejection": "FINANCIAL_PRECISION_EXCEEDED",
            "case_id": case_id,
            "rejection_source": "erp_match_precision_v1",
            "supplier_origin": "bearer",
        }
        audit = await client.get(f"/api/v1/cases/{case_id}/audit", headers=headers)
        assert audit.status_code == 200, audit.text
        assert "intake_birth" not in audit.text
        assert "precision_rejection_evidence" not in audit.text
        assert str(active_epoch) not in audit.text
        events = audit.json()["audit_events"]
        event = next(event for event in events if event["action"] == "INTAKE_VALIDATION_REJECTED"
                     and event["idempotency_key"] == "erp-precision-replay")
        assert event["checkpoint_ref"] == (link["checkpoint_id"] if link else None)
        mismatch = await client.post(url, json={**payload, "external_event_id": "changed"}, headers=keyed)
        assert mismatch.status_code == 409
        assert mismatch.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        eligible = evidence in ("valid", "identity_fails")
        if eligible:
            async def counting_dispatch(*args, **kwargs):
                dispatches.append((args, kwargs))
                return await original_post(*args, **kwargs)

            monkeypatch.setattr(LegacyERPClient, "post_resolution", counting_dispatch)
        corrected = await client.post(url, json=payload, headers={**headers, "X-Idempotency-Key": "erp-precision-corrected"})
        if eligible:
            assert corrected.status_code == 200, corrected.text
            corrected_body = corrected.json()
            assert corrected_body["case_id"] == case_id
            assert corrected_body["workflow_thread_id"] == thread_id
            assert corrected_body["idempotency_outcome"] == "ACCEPTED"
            async with tenant_session(env["tenants"]["acme-industrial"]) as session:
                corrected_row = (await session.execute(text(
                    "SELECT status, pause_reason, checkpoint_version, ledger_json "
                    "FROM exception_cases WHERE id = :case_id"
                ), {"case_id": case_id})).mappings().one()
            assert corrected_row["checkpoint_version"] == 2
            assert (corrected_row["status"], corrected_row["pause_reason"]) == (
                "HITL_PAUSED", "SUPPLIER_IDENTITY_UNVERIFIED",
            )
            assert "intake_birth" not in corrected_row["ledger_json"]
            assert "precision_rejection_evidence" not in corrected_row["ledger_json"]
            detail = await client.get(f"/api/v1/cases/{case_id}", headers=headers)
            audit_after = await client.get(f"/api/v1/cases/{case_id}/audit", headers=headers)
            assert detail.status_code == 200, detail.text
            assert audit_after.status_code == 200, audit_after.text
            for projected in (detail.text, audit_after.text):
                assert "intake_birth" not in projected
                assert "precision_rejection_evidence" not in projected
                assert str(active_epoch) not in projected
            actions = [event["action"] for event in audit_after.json()["audit_events"]]
            assert "INTAKE_CORRECTION_ADMITTED" in actions
            corrected_replay = await client.post(
                url, json=payload, headers={**headers, "X-Idempotency-Key": "erp-precision-corrected"},
            )
            assert corrected_replay.status_code == 200, corrected_replay.text
            assert corrected_replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
            assert corrected_replay.json()["case_id"] == case_id
            original_replay = await client.post(url, json=payload, headers=keyed)
            assert original_replay.status_code == 422, original_replay.text
            assert original_replay.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
            assert original_replay.json()["detail"] == {"case_id": case_id}
            third = await client.post(
                url, json=payload, headers={**headers, "X-Idempotency-Key": "erp-precision-third"},
            )
            assert third.status_code == 409, third.text
            assert third.json()["error_code"] == "DUPLICATE_INVOICE"
            assert third.json()["detail"]["existing_case_id"] == case_id
            assert dispatches == []
        else:
            assert corrected.status_code == 409, corrected.text
            assert corrected.json()["error_code"] == "DUPLICATE_INVOICE"
            assert corrected.json()["detail"]["existing_case_id"] == case_id
            assert dispatches == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_posts_to_erp_once(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.graph import nodes as graph_nodes
    from app.integrations.erp_client import LegacyERPClient

    dispatches: list[tuple[Any, ...]] = []
    original_post = LegacyERPClient.post_resolution

    async def counting_post(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        dispatches.append(args)
        return await original_post(self, *args, **kwargs)

    monkeypatch.setattr(LegacyERPClient, "post_resolution", counting_post)
    # Admission requires bearer origin; model an attesting connector at the graph
    # supplier-evidence boundary so the admitted attempt can auto-approve and post.
    monkeypatch.setattr(graph_nodes, "trusted_supplier_evidence", lambda value: True)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        tenant_id = env["tenants"]["acme-industrial"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-CORRECTION-POST")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "correction-post-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        assert dispatches == []
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        corrected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "correction-post-fresh"},
        )
        assert corrected.status_code == 200, corrected.text
        corrected_body = corrected.json()
        assert corrected_body["case_id"] == case_id
        assert corrected_body["workflow_thread_id"] == make_thread_id(tenant_id, case_id)
        assert corrected_body["idempotency_outcome"] == "ACCEPTED"
        assert corrected_body["status"] == "AUTO_APPROVED"
        assert len(dispatches) == 1
        async with tenant_session(tenant_id) as session:
            row = (await session.execute(text(
                "SELECT status, checkpoint_version FROM exception_cases WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
        assert (row["status"], row["checkpoint_version"]) == ("AUTO_APPROVED", 2)
        assert "INTAKE_CORRECTION_ADMITTED" in actions
        k1_replay = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "correction-post-original"},
        )
        assert k1_replay.status_code == 422, k1_replay.text
        assert k1_replay.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
        assert k1_replay.json()["detail"] == {"case_id": case_id}
        k2_replay = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "correction-post-fresh"},
        )
        assert k2_replay.status_code == 200, k2_replay.text
        assert k2_replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert k2_replay.json()["case_id"] == case_id
        assert len(dispatches) == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_denies_other_caller_role_and_signed_origin(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.integrations.erp_client import LegacyERPClient

    dispatches: list[tuple[Any, ...]] = []
    original_post = LegacyERPClient.post_resolution

    async def counting_post(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        dispatches.append(args)
        return await original_post(self, *args, **kwargs)

    monkeypatch.setattr(LegacyERPClient, "post_resolution", counting_post)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        analyst = await env["demo_headers"](
            client, tenant_slug="acme-industrial", role="analyst", actor_suffix="orig",
        )
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-DENIED")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**analyst, "X-Idempotency-Key": "denied-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        tenant_id = str(env["tenants"]["acme-industrial"])
        other_analyst = await env["demo_headers"](
            client, tenant_slug="acme-industrial", role="analyst", actor_suffix="other",
        )
        admin = await env["demo_headers"](
            client, tenant_slug="acme-industrial", role="tenant_admin", actor_suffix="admin",
        )
        for index, attempt_headers in enumerate((other_analyst, admin)):
            denied = await client.post(
                url, json=payload, headers={**attempt_headers, "X-Idempotency-Key": f"denied-{index}"},
            )
            assert denied.status_code == 409, denied.text
            assert denied.json()["error_code"] == "DUPLICATE_INVOICE"
            assert denied.json()["detail"]["existing_case_id"] == case_id
        signed_key = "denied-signed"
        raw_body = json.dumps(payload, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        canonical = "\n".join((
            "POST", url, tenant_id, signed_key, timestamp, hashlib.sha256(raw_body).hexdigest(),
        ))
        secret = get_settings().webhook_tenant_secrets[tenant_id].encode()
        signature = "sha256=" + hmac.new(secret, canonical.encode(), hashlib.sha256).hexdigest()
        signed = await client.post(url, content=raw_body, headers={
            "Content-Type": "application/json", "X-ERP-Signature": signature,
            "X-Tenant-ID": tenant_id, "X-ERP-Timestamp": timestamp,
            "X-Idempotency-Key": signed_key,
        })
        assert signed.status_code == 409, signed.text
        assert signed.json()["error_code"] == "DUPLICATE_INVOICE"
        assert signed.json()["detail"]["existing_case_id"] == case_id
        async with tenant_session(env["tenants"]["acme-industrial"]) as session:
            row = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version, ledger_json "
                "FROM exception_cases WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
        assert (row["status"], row["pause_reason"], row["checkpoint_version"]) == (
            "POLICY_BLOCKED", "FINANCIAL_PRECISION_EXCEEDED", 1,
        )
        assert row["ledger_json"].get("precision_rejection_evidence") is not None
        assert "INTAKE_CORRECTION_ADMITTED" not in actions
        assert dispatches == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_concurrent_fresh_keys_admit_once(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.integrations.erp_client import LegacyERPClient
    from app.services.precision_admission import PRE_ADMISSION_BUSY_MARKER

    posts: list[tuple[Any, ...]] = []
    original_post = LegacyERPClient.post_resolution

    async def counting_post(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        posts.append(args)
        return await original_post(self, *args, **kwargs)

    monkeypatch.setattr(LegacyERPClient, "post_resolution", counting_post)

    entered_validation = asyncio.Event()
    release_validation = asyncio.Event()
    original_validate = case_service.validate_precision_rejection_checkpoint

    async def paused_validation(*args: Any, **kwargs: Any) -> bool:
        entered_validation.set()
        await release_validation.wait()
        return await original_validate(*args, **kwargs)

    monkeypatch.setattr(case_service, "validate_precision_rejection_checkpoint", paused_validation)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        tenant = env["tenants"]["acme-industrial"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-RACE")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "race-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        winner_key, contender_key = "race-fresh-a", "race-fresh-b"

        async def correct(key: str) -> httpx.Response:
            return await client.post(url, json=payload, headers={**headers, "X-Idempotency-Key": key})

        winner_task = asyncio.create_task(correct(winner_key))
        try:
            await asyncio.wait_for(entered_validation.wait(), timeout=10)
            contender = await correct(contender_key)
            async with tenant_session(tenant) as session:
                marked = (await session.execute(text(
                    "SELECT response_json FROM idempotency_records "
                    "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
                ), {"key": contender_key})).scalar_one()
            assert marked == {
                "pre_admission_retry": PRE_ADMISSION_BUSY_MARKER, "case_id": case_id,
            }
            audit_while_marked = await client.get(
                f"/api/v1/cases/{case_id}/audit", headers=headers,
            )
            detail_while_marked = await client.get(
                f"/api/v1/cases/{case_id}", headers=headers,
            )
            assert audit_while_marked.status_code == 200, audit_while_marked.text
            assert detail_while_marked.status_code == 200, detail_while_marked.text
            assert "pre_admission_retry" not in audit_while_marked.text
            assert "pre_admission_retry" not in detail_while_marked.text
            marked_record = next(
                record for record in audit_while_marked.json()["idempotency_records"]
                if record["idempotency_key"] == contender_key
            )
            assert marked_record["response_json"] is None
        finally:
            release_validation.set()
        winner = await winner_task
        assert contender.status_code == 409, contender.text
        assert contender.json()["error_code"] == "CHECKPOINT_WRITER_BUSY"
        assert winner.status_code == 200, winner.text
        winner_body = winner.json()
        assert winner_body["case_id"] == case_id
        assert winner_body["idempotency_outcome"] == "ACCEPTED"
        async with tenant_session(tenant) as session:
            row = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version FROM exception_cases "
                "WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
            held = (await session.execute(text(
                "SELECT outcome, jsonb_typeof(response_json) FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": contender_key})).one()
        assert (row["status"], row["pause_reason"], row["checkpoint_version"]) == (
            "HITL_PAUSED", "SUPPLIER_IDENTITY_UNVERIFIED", 2,
        )
        assert "INTAKE_CORRECTION_ADMITTED" in actions
        assert held == ("FAILED", "object")
        assert posts == []
        retried = await correct(contender_key)
        assert retried.status_code == 409, retried.text
        assert retried.json()["error_code"] == "DUPLICATE_INVOICE"
        assert retried.json()["detail"]["existing_case_id"] == case_id
        async with tenant_session(tenant) as session:
            cleared = (await session.execute(text(
                "SELECT outcome, response_json IS NULL FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": contender_key})).one()
        assert cleared == ("FAILED", True)
        retried_again = await correct(contender_key)
        assert retried_again.status_code == 409, retried_again.text
        assert retried_again.json()["error_code"] == "DUPLICATE_INVOICE"
        assert retried_again.json()["detail"]["existing_case_id"] == case_id
        original_replay = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "race-original"},
        )
        assert original_replay.status_code == 422, original_replay.text
        assert original_replay.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
        assert original_replay.json()["detail"] == {"case_id": case_id}
        winner_replay = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": winner_key},
        )
        assert winner_replay.status_code == 200, winner_replay.text
        assert winner_replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert winner_replay.json()["case_id"] == case_id
        assert posts == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_retries_same_key_after_transient_writer_busy(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.integrations.erp_client import LegacyERPClient
    from app.services.precision_admission import PRE_ADMISSION_BUSY_MARKER

    posts: list[tuple[Any, ...]] = []

    async def unexpected_post(*args: Any, **kwargs: Any) -> dict[str, Any]:
        posts.append(args)
        raise AssertionError("precision correction retry must not dispatch to ERP")

    monkeypatch.setattr(LegacyERPClient, "post_resolution", unexpected_post)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        tenant = env["tenants"]["acme-industrial"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-BUSY-RETRY")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "busy-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        thread_id = make_thread_id(tenant, case_id)
        key = "busy-corrected"
        keyed = {**headers, "X-Idempotency-Key": key}

        async with checkpoint_saver(ddl=False, exclusive_thread_id=thread_id):
            busy = await client.post(url, json=payload, headers=keyed)
        assert busy.status_code == 409, busy.text
        assert busy.json()["error_code"] == "CHECKPOINT_WRITER_BUSY"
        async with tenant_session(tenant) as session:
            held = (await session.execute(text(
                "SELECT outcome, attempt_generation, response_json FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": key})).mappings().one()
        assert held["outcome"] == "FAILED"
        assert held["attempt_generation"] == 1
        assert held["response_json"] == {
            "pre_admission_retry": PRE_ADMISSION_BUSY_MARKER, "case_id": case_id,
        }
        audit_while_marked = await client.get(
            f"/api/v1/cases/{case_id}/audit", headers=headers,
        )
        detail_while_marked = await client.get(
            f"/api/v1/cases/{case_id}", headers=headers,
        )
        assert audit_while_marked.status_code == 200, audit_while_marked.text
        assert detail_while_marked.status_code == 200, detail_while_marked.text
        assert "pre_admission_retry" not in audit_while_marked.text
        assert "pre_admission_retry" not in detail_while_marked.text
        marked_record = next(
            item for item in audit_while_marked.json()["idempotency_records"]
            if item["idempotency_key"] == key
        )
        assert marked_record["response_json"] is None
        mismatch = await client.post(
            url, json={**payload, "external_event_id": "changed-busy-event"}, headers=keyed,
        )
        assert mismatch.status_code == 409, mismatch.text
        assert mismatch.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        observed_admitted_null: list[bool] = []
        original_run = case_service.run_case_workflow

        async def observing_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
            async with tenant_session(tenant) as session:
                observed_admitted_null.append((await session.execute(text(
                    "SELECT response_json IS NULL FROM idempotency_records "
                    "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
                ), {"key": key})).scalar_one())
            return await original_run(*args, **kwargs)

        monkeypatch.setattr(case_service, "run_case_workflow", observing_run)
        retried = await client.post(url, json=payload, headers=keyed)
        assert retried.status_code == 200, retried.text
        body = retried.json()
        assert body["case_id"] == case_id
        assert body["status"] == "HITL_PAUSED"
        assert body["idempotency_outcome"] == "ACCEPTED"
        async with tenant_session(tenant) as session:
            case = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version FROM exception_cases "
                "WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            record = (await session.execute(text(
                "SELECT outcome, attempt_generation, response_json FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": key})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
        assert (case["status"], case["checkpoint_version"]) == ("HITL_PAUSED", 2)
        assert record["outcome"] == "ACCEPTED"
        assert record["attempt_generation"] == 2
        assert isinstance(record["response_json"], dict)
        assert "pre_admission_retry" not in record["response_json"]
        assert observed_admitted_null == [True]
        assert "INTAKE_CORRECTION_ADMITTED" in actions
        replay = await client.post(url, json=payload, headers=keyed)
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert replay.json()["case_id"] == case_id
        original_replay = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "busy-original"},
        )
        assert original_replay.status_code == 422, original_replay.text
        assert original_replay.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
        assert original_replay.json()["detail"] == {"case_id": case_id}
        assert posts == []


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [
    "post_422_erp_history", "post_422_epoch_rollover", "post_422_stale_checkpoint",
])
async def test_precision_correction_denies_post_rejection_drift(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    drift: str,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.integrations.erp_client import LegacyERPClient

    dispatches: list[tuple[Any, ...]] = []

    async def unexpected_dispatch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        dispatches.append(args)
        raise AssertionError("post-rejection drift must not dispatch to ERP")

    monkeypatch.setattr(LegacyERPClient, "post_resolution", unexpected_dispatch)
    if drift == "post_422_stale_checkpoint":
        original_validate = case_service.validate_precision_rejection_checkpoint

        async def validate_stale_checkpoint(
            graph: Any, saver: Any, thread_id: str, link: dict[str, Any], **kwargs: Any,
        ) -> bool:
            stale_link = {**link, "checkpoint_id": "stale-post-422-checkpoint"}
            return await original_validate(graph, saver, thread_id, stale_link, **kwargs)

        monkeypatch.setattr(
            case_service, "validate_precision_rejection_checkpoint", validate_stale_checkpoint,
        )

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        tenant = env["tenants"]["acme-industrial"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-DRIFT")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "drift-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        async with tenant_session(tenant) as session:
            ledger = (await session.execute(text(
                "SELECT ledger_json FROM exception_cases WHERE id = :case_id"
            ), {"case_id": case_id})).scalar_one()
        assert ledger.get("precision_rejection_evidence") is not None
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        if drift == "post_422_erp_history":
            async with tenant_session(tenant) as session:
                version = (await session.execute(text(
                    "SELECT version FROM tenant_policies"
                ))).scalar_one()
            result = await reserve_erp_intent(
                tenant, "erp_resolution", "post-422-history", {},
                expected_policy_version=version, owner_case_id=case_id,
            )
            assert result["action"] == "PROCEED_NEW"
        elif drift == "post_422_epoch_rollover":
            async def migrate(command: str, revision: str) -> None:
                process = await asyncio.create_subprocess_exec("alembic", command, revision)
                try:
                    assert await asyncio.wait_for(process.wait(), 30) == 0
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()

            try:
                await migrate("downgrade", "0006_erp_writer_protocol")
            finally:
                await migrate("upgrade", "head")
        corrected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "drift-fresh"},
        )
        assert corrected.status_code == 409, corrected.text
        assert corrected.json()["error_code"] == "DUPLICATE_INVOICE"
        assert corrected.json()["detail"]["existing_case_id"] == case_id
        async with tenant_session(tenant) as session:
            case = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version FROM exception_cases "
                "WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
        assert (case["status"], case["pause_reason"], case["checkpoint_version"]) == (
            "POLICY_BLOCKED", "FINANCIAL_PRECISION_EXCEEDED", 1,
        )
        assert "INTAKE_CORRECTION_ADMITTED" not in actions
        assert dispatches == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_unpatched_bearer_blocks_approval(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.integrations.erp_client import LegacyERPClient

    dispatches: list[tuple[Any, ...]] = []

    async def unexpected_dispatch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        dispatches.append(args)
        raise AssertionError("unverified bearer supplier must not dispatch to ERP")

    monkeypatch.setattr(LegacyERPClient, "post_resolution", unexpected_dispatch)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        headers = env["demo_headers"]
        analyst = await headers(client, tenant_slug="acme-industrial", role="analyst")
        approver = await headers(client, tenant_slug="acme-industrial", role="finance_approver")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-UNPATCHED")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**analyst, "X-Idempotency-Key": "unpatched-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        corrected = await client.post(
            url, json=payload, headers={**analyst, "X-Idempotency-Key": "unpatched-fresh"},
        )
        assert corrected.status_code == 200, corrected.text
        assert corrected.json()["case_id"] == case_id
        assert corrected.json()["status"] == "HITL_PAUSED"
        denied = await client.post(
            f"/api/v1/cases/{case_id}/decisions",
            json={
                "decision": "APPROVE_POST", "note": "Attempt approval on unverified bearer",
                "expected_checkpoint_version": 2, "expected_policy_version": 1,
            },
            headers={**approver, "X-Idempotency-Key": "unpatched-approve"},
        )
        assert denied.status_code == 403, denied.text
        assert denied.json()["error_code"] == "SUPPLIER_IDENTITY_UNVERIFIED"
        async with tenant_session(env["tenants"]["acme-industrial"]) as session:
            case = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version FROM exception_cases "
                "WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
        assert (case["status"], case["pause_reason"], case["checkpoint_version"]) == (
            "HITL_PAUSED", "SUPPLIER_IDENTITY_UNVERIFIED", 2,
        )
        assert dispatches == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_recovers_version2_late_receipt(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.graph import nodes as graph_nodes

    monkeypatch.setattr(graph_nodes, "trusted_supplier_evidence", lambda value: True)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        asgi_erp = env["erp_transport"]
        post_calls = 0
        receipt_calls = 0
        posting_id: str | None = None
        receipt_mode = "hidden"

        class LateReceiptTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal post_calls, receipt_calls, posting_id
                if request.url.path.endswith("/post-resolution"):
                    post_calls += 1
                    result = await asgi_erp.handle_async_request(request)
                    assert result.status_code == 200
                    posting_id = json.loads(await result.aread())["erp_posting_id"]
                    raise httpx.ReadTimeout("ERP committed but the response was lost", request=request)
                if request.url.path.endswith("/posting-receipt"):
                    receipt_calls += 1
                    if receipt_mode == "hidden":
                        return httpx.Response(404)
                    return await asgi_erp.handle_async_request(request)
                return await asgi_erp.handle_async_request(request)

        monkeypatch.setattr(case_service, "get_erp_transport", LateReceiptTransport)

        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        tenant = env["tenants"]["acme-industrial"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-V2-LATE")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "v2-late-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", po)
        key = "v2-late-fresh"
        keyed = {**headers, "X-Idempotency-Key": key}
        ambiguous = await client.post(url, json=payload, headers=keyed)
        assert ambiguous.status_code == 504, ambiguous.text
        assert ambiguous.json()["error_code"] == "ERP_OUTCOME_UNKNOWN"
        async with tenant_session(tenant) as session:
            record = (await session.execute(text(
                "SELECT outcome, response_json FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": key})).mappings().one()
        assert record["outcome"] == "UNKNOWN"
        link = (record["response_json"] or {}).get("recovery_link")
        assert link is not None
        assert link["case_id"] == case_id
        assert link["case_version"] == 2
        assert post_calls == 1
        assert posting_id is not None
        async with tenant_session(tenant) as session:
            pending = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version FROM exception_cases "
                "WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
        assert (pending["status"], pending["pause_reason"], pending["checkpoint_version"]) == (
            "HITL_PAUSED", "UNKNOWN_OUTCOME", 2,
        )
        receipt_mode = "visible"
        recovered = await client.post(url, json=payload, headers=keyed)
        assert recovered.status_code == 200, recovered.text
        body = recovered.json()
        assert body["case_id"] == case_id
        assert body["status"] == "AUTO_APPROVED"
        assert body["idempotency_outcome"] == "ACCEPTED"
        assert post_calls == 1
        assert receipt_calls >= 1
        async with tenant_session(tenant) as session:
            case = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version, ledger_json "
                "FROM exception_cases WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
        assert (case["status"], case["pause_reason"], case["checkpoint_version"]) == (
            "AUTO_APPROVED", None, 3,
        )
        assert case["ledger_json"].get("erp_posting_id") == posting_id
        assert "INTAKE_CORRECTION_ADMITTED" in actions
        assert "ERP_RECEIPT_RECONCILED" in actions
        replay = await client.post(url, json=payload, headers=keyed)
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        assert replay.json()["case_id"] == case_id
        original_replay = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "v2-late-original"},
        )
        assert original_replay.status_code == 422, original_replay.text
        assert original_replay.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
        assert original_replay.json()["detail"] == {"case_id": case_id}
        assert post_calls == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_precision_correction_second_precision_failure_stays_closed(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from legacy_erp.app.fixtures import PURCHASE_ORDERS

    from app.integrations.erp_client import LegacyERPClient

    dispatches: list[tuple[Any, ...]] = []

    async def unexpected_dispatch(*args: Any, **kwargs: Any) -> dict[str, Any]:
        dispatches.append(args)
        raise AssertionError("precision rejection must not dispatch")

    monkeypatch.setattr(LegacyERPClient, "post_resolution", unexpected_dispatch)

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        po = PURCHASE_ORDERS["PO-ACME-1001"]
        monkeypatch.setitem(PURCHASE_ORDERS, "PO-ACME-1001", {
            **po, "items": [{**po["items"][0], "unit_price": "0.0001"}],
        })
        client = env["client"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        payload = _valid_webhook_payload(external_invoice_id="INV-PRECISION-REPEAT")
        url = "/api/v1/webhooks/erp/invoice"
        rejected = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "repeat-original"},
        )
        assert rejected.status_code == 422, rejected.text
        case_id = rejected.json()["detail"]["case_id"]
        repeated = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "repeat-fresh"},
        )
        assert repeated.status_code == 422, repeated.text
        assert repeated.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"
        assert repeated.json()["detail"] == {"case_id": case_id}
        async with tenant_session(env["tenants"]["acme-industrial"]) as session:
            row = (await session.execute(text(
                "SELECT status, pause_reason, checkpoint_version, ledger_json "
                "FROM exception_cases WHERE id = :case_id"
            ), {"case_id": case_id})).mappings().one()
            actions = [r[0] for r in (await session.execute(text(
                "SELECT action FROM audit_events WHERE case_id = :case_id"
            ), {"case_id": case_id})).all()]
        assert (row["status"], row["pause_reason"], row["checkpoint_version"]) == (
            "POLICY_BLOCKED", "FINANCIAL_PRECISION_EXCEEDED", 2,
        )
        assert "precision_rejection_evidence" not in row["ledger_json"]
        assert "INTAKE_CORRECTION_ADMITTED" in actions
        third = await client.post(
            url, json=payload, headers={**headers, "X-Idempotency-Key": "repeat-third"},
        )
        assert third.status_code == 409, third.text
        assert third.json()["error_code"] == "DUPLICATE_INVOICE"
        assert third.json()["detail"]["existing_case_id"] == case_id
        assert dispatches == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_generic_precision_error_does_not_claim_erp_provenance(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from app.api.errors import DomainError

    async def fail_graph(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise DomainError(422, "FINANCIAL_PRECISION_EXCEEDED", "Calculated financial value exceeds supported precision")

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        monkeypatch.setattr(case_service, "run_case_workflow", fail_graph)
        client = env["client"]
        headers = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        headers["X-Idempotency-Key"] = "generic-precision"
        response = await client.post(
            "/api/v1/webhooks/erp/invoice", json=_valid_webhook_payload(), headers=headers,
        )
        assert response.status_code == 422
        async with tenant_session(env["tenants"]["acme-industrial"]) as session:
            stored = (await session.execute(text(
                "SELECT response_json FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": "generic-precision"})).scalar_one()
        assert stored == {
            "deterministic_rejection": "FINANCIAL_PRECISION_EXCEEDED",
            "case_id": response.json()["detail"]["case_id"],
        }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rejected_resume_projects_replacement_pause(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        analyst = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        approver = await env["demo_headers"](client, tenant_slug="acme-industrial", role="finance_approver")
        admin = await env["demo_headers"](client, tenant_slug="acme-industrial", role="tenant_admin")
        response = await client.post(
            "/api/v1/simulator/run", json={"scenario_id": "contract_tier_price_variance"},
            headers={**analyst, "X-Idempotency-Key": "replacement-pause-intake"},
        )
        assert response.status_code == 200, response.text
        case_id = response.json()["case_id"]
        real_resume = case_service.resume_case_workflow

        async def update_before_resume(*args: Any, **kwargs: Any) -> dict[str, Any]:
            updated = await client.put("/api/v1/policy", json={
                "expected_version": 1, "auto_approve_max_amount": "50.00",
                "auto_approve_max_pct": "1.00", "threshold_combination_mode": "AND",
                "inclusive_bounds": True, "dual_approval_threshold_amount": "10000.00",
                "required_approvals_high_value": 2, "eligible_approver_roles": ["finance_approver"],
            }, headers=admin)
            assert updated.status_code == 200, updated.text
            return await real_resume(*args, **kwargs)

        monkeypatch.setattr(case_service, "resume_case_workflow", update_before_resume)
        rejected = await client.post(f"/api/v1/cases/{case_id}/decisions", json={
            "decision": "ESCALATE", "note": "Review policy change", "escalation_target": "finance",
            "expected_checkpoint_version": 1, "expected_policy_version": 1,
        }, headers={**approver, "X-Idempotency-Key": "replacement-pause-rejected"})
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["current_checkpoint_version"] == 2
        monkeypatch.setattr(case_service, "resume_case_workflow", real_resume)
        retried = await client.post(f"/api/v1/cases/{case_id}/decisions", json={
            "decision": "ESCALATE", "note": "Review policy change", "escalation_target": "finance",
            "expected_checkpoint_version": 2, "expected_policy_version": 2,
        }, headers={**approver, "X-Idempotency-Key": "replacement-pause-retry"})
        assert retried.status_code == 200, retried.text
        assert retried.json()["status"] == "ESCALATED"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("decision_route", [False, True])
async def test_policy_change_at_reservation_escalates_with_case_reference(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    decision_route: bool,
) -> None:
    _use_trusted_webhook_fixture(monkeypatch)
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        headers = env["demo_headers"]
        analyst = await headers(client, tenant_slug="acme-industrial", role="analyst")
        admin = await headers(client, tenant_slug="acme-industrial", role="tenant_admin")
        approver = await headers(client, tenant_slug="acme-industrial", role="finance_approver")
        path = "/api/v1/webhooks/erp/invoice"
        payload = _valid_webhook_payload(external_invoice_id="INV-POLICY-AT-RESERVATION")
        auth = analyst
        if decision_route:
            pending = await client.post(
                "/api/v1/simulator/run", json={"scenario_id": "contract_tier_price_variance"},
                headers={**analyst, "X-Idempotency-Key": "policy-deferral-setup"},
            )
            assert pending.status_code == 200, pending.text
            case_id = pending.json()["case_id"]
            path = f"/api/v1/cases/{case_id}/decisions"
            payload = {
                "decision": "SHORT_PAY", "note": "Review supplier contract",
                "short_pay_amount": "600.00",
                "expected_checkpoint_version": 1, "expected_policy_version": 1,
            }
            auth = approver

        reserve = case_service.reserve_erp_intent
        reserve_calls = 0
        post_calls = 0

        async def change_policy_then_reserve(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal reserve_calls
            reserve_calls += 1
            updated = await client.put("/api/v1/policy", json={
                "expected_version": 1, "auto_approve_max_amount": "50.00",
                "auto_approve_max_pct": "1.00", "threshold_combination_mode": "AND",
                "inclusive_bounds": True, "dual_approval_threshold_amount": "10000.00",
                "required_approvals_high_value": 2, "eligible_approver_roles": ["finance_approver"],
            }, headers=admin)
            assert updated.status_code == 200, updated.text
            return await reserve(*args, **kwargs)

        async def unexpected_post(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal post_calls
            post_calls += 1
            raise AssertionError("An escalated case must not dispatch to ERP")

        monkeypatch.setattr(case_service, "reserve_erp_intent", change_policy_then_reserve)
        monkeypatch.setattr(case_service.LegacyERPClient, "post_resolution", unexpected_post)
        request_headers = {**auth, "X-Idempotency-Key": "policy-deferral"}
        rejected = await client.post(path, json=payload, headers=request_headers)
        assert rejected.status_code == 409, rejected.text
        error = rejected.json()
        assert error["error_code"] == "STALE_CASE_CONFLICT"
        detail = error["detail"]
        assert detail["status"] == "ESCALATED"
        assert detail["current_policy_version"] == 2
        assert detail["current_checkpoint_version"] == (2 if decision_route else 1)
        if decision_route:
            assert detail["case_id"] == case_id
        case = await client.get(f"/api/v1/cases/{detail['case_id']}", headers=approver)
        assert case.status_code == 200, case.text
        assert case.json()["case_summary"]["status"] == "ESCALATED"
        replay = await client.post(path, json=payload, headers=request_headers)
        assert replay.status_code == 409, replay.text
        assert replay.json()["error_code"] == error["error_code"]
        assert replay.json()["detail"] == detail
        changed_payload = {**payload, **(
            {"note": "A different decision note"} if decision_route else
            {"external_event_id": "different-event"}
        )}
        mismatch = await client.post(path, json=changed_payload, headers=request_headers)
        assert mismatch.status_code == 409, mismatch.text
        assert mismatch.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        if decision_route:
            other_approver = await headers(
                client, tenant_slug="acme-industrial", role="finance_approver",
                actor_suffix="other-policy-approver",
            )
            other_actor = await client.post(
                path, json=payload,
                headers={**other_approver, "X-Idempotency-Key": "policy-deferral"},
            )
            assert other_actor.status_code == 409, other_actor.text
            assert other_actor.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"
        assert reserve_calls == 1
        assert post_calls == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_e2e_small_pool_concurrent_decisions_and_precision_422_no_stub(
    integration_urls: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Small pool never deadlocks on concurrent decisions; 422 precision overflow leaves no stub."""
    small_engine = create_async_engine(
        integration_urls["DATABASE_URL_APP"],
        pool_size=2,
        max_overflow=0,
        pool_timeout=5,
    )
    try:
        async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
            client: httpx.AsyncClient = env["client"]
            demo_headers = env["demo_headers"]
            from sqlalchemy.ext.asyncio import async_sessionmaker

            small_factory = async_sessionmaker(small_engine, expire_on_commit=False)
            monkeypatch.setattr("app.db.session.get_session_factory", lambda: small_factory)
            monkeypatch.setattr("app.db.engine.get_engine", lambda _s=None: small_engine)

            analyst_hdrs = await demo_headers(
                client, tenant_slug="acme-industrial", role="analyst", actor_suffix="ana-pool"
            )
            approver_hdrs = await demo_headers(
                client, tenant_slug="acme-industrial", role="finance_approver", actor_suffix="fin-pool"
            )

            # Derived invoice total overflow returns 422 without stranding an INGESTING stub.
            overflow_payload = _valid_webhook_payload(
                external_invoice_id="INV-OVERFLOW-422",
                invoice_total="1000000000000",
                subtotal="1000000000000",
                tax_amount="0",
                line_items=[
                    {"line_number": 1, "sku": "SKU-BIG", "quantity": "100000000", "unit_price": "10000000"},
                ],
            )
            overflow_resp = await client.post(
                "/api/v1/webhooks/erp/invoice",
                json=overflow_payload,
                headers={**analyst_hdrs, "X-Idempotency-Key": "wh-overflow-422"},
            )
            assert overflow_resp.status_code == 422
            assert overflow_resp.json()["error_code"] == "FINANCIAL_PRECISION_EXCEEDED"

            # Create a paused case via simulator, then fire 4 concurrent decisions on a pool_size=2 engine.
            sim = await client.post(
                "/api/v1/simulator/run",
                json={"scenario_id": "contract_tier_price_variance"},
                headers={**analyst_hdrs, "X-Idempotency-Key": "sim-pool-1"},
            )
            assert sim.status_code == 200 and sim.json()["final_status"] == "HITL_PAUSED"
            cid = sim.json()["case_id"]

            async def _decide(idx: int) -> httpx.Response:
                return await client.post(
                    f"/api/v1/cases/{cid}/decisions",
                    json={
                        "decision": "APPROVE_POST",
                        "note": f"Concurrent approve {idx}",
                        "expected_checkpoint_version": 1,
                        "expected_policy_version": 1,
                    },
                    headers={**approver_hdrs, "X-Idempotency-Key": f"dec-pool-{idx}"},
                )

            responses = await asyncio.gather(*(_decide(i) for i in range(4)))
            codes = [r.status_code for r in responses]
            assert 500 not in codes and 504 not in codes
            assert codes.count(200) == 1
            assert all(code in (200, 403, 409) for code in codes)

            # Verify zero decision reservations remain stuck IN_FLIGHT.
            auditor_hdrs = await demo_headers(
                client, tenant_slug="acme-industrial", role="auditor", actor_suffix="aud-pool"
            )
            audit = (await client.get(f"/api/v1/cases/{cid}/audit", headers=auditor_hdrs)).json()
            assert not any(
                rec["scope"] == f"decision:{cid}" and rec["outcome"] == "IN_FLIGHT"
                for rec in audit["idempotency_records"]
            )
    finally:
        await small_engine.dispose()

@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("prior_erp_outcome", [None, "IN_FLIGHT", "FAILED"])
async def test_checkpoint_writer_contention_http_retry(
    integration_urls, monkeypatch, tmp_path, prior_erp_outcome,
):
    _use_trusted_webhook_fixture(monkeypatch)
    from unittest.mock import AsyncMock

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        transport = env["erp_transport"]
        erp_requests = AsyncMock(wraps=transport.handle_async_request)
        monkeypatch.setattr(transport, "handle_async_request", erp_requests)
        analyst = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        approver = await env["demo_headers"](client, tenant_slug="acme-industrial", role="finance_approver")
        tenant = env["tenants"]["acme-industrial"]
        case_id = uuid4()
        payload = _valid_webhook_payload(
            external_event_id="evt-lock-6006", external_invoice_id="INV-LOCK-6006",
            vendor_name="Titan Machines", vendor_code="V-TTN-600", po_number="PO-ACME-6006",
            invoice_total="14500.00", subtotal="14500.00",
            line_items=[{"line_number": 1, "sku": "TTN-600", "quantity": "1", "unit_price": "14500.00"}],
        )
        headers = {**analyst, "X-Idempotency-Key": "wh-lock-6006"}
        thread_id = make_thread_id(tenant, case_id)
        async with checkpoint_saver(exclusive_thread_id=thread_id) as saver:
            with monkeypatch.context() as patch:
                patch.setattr(case_service, "uuid4", lambda: case_id)
                busy = await client.post("/api/v1/webhooks/erp/invoice", json=payload, headers=headers)
            assert busy.status_code == 409, busy.text
            assert busy.json()["error_code"] == "CHECKPOINT_WRITER_BUSY"
            assert erp_requests.await_count == 0
            assert await saver.aget_tuple({"configurable": {"thread_id": thread_id}}) is None
            async with tenant_session(tenant) as session:
                before_case = (await session.execute(text(
                    "SELECT status, checkpoint_version, ledger_json FROM exception_cases WHERE id = :id"
                ), {"id": case_id})).mappings().one()
            retry_busy = await client.post("/api/v1/webhooks/erp/invoice", json=payload, headers=headers)
            assert retry_busy.status_code == 409, retry_busy.text
            assert retry_busy.json()["error_code"] == "CHECKPOINT_WRITER_BUSY"
            async with tenant_session(tenant) as session:
                after_case = (await session.execute(text(
                    "SELECT status, checkpoint_version, ledger_json FROM exception_cases WHERE id = :id"
                ), {"id": case_id})).mappings().one()
            assert before_case == after_case
            assert erp_requests.await_count == 0
            assert await saver.aget_tuple({"configurable": {"thread_id": thread_id}}) is None

        @asynccontextmanager
        async def checkpoint_after_case_changes(**kwargs):
            async with checkpoint_saver(**kwargs) as saver:
                async with tenant_session(tenant) as session:
                    await session.execute(text(
                        "UPDATE exception_cases SET checkpoint_version = 2 WHERE id = :id"
                    ), {"id": case_id})
                yield saver

        with monkeypatch.context() as patch:
            patch.setattr(case_service, "checkpoint_saver", checkpoint_after_case_changes)
            changed = await client.post("/api/v1/webhooks/erp/invoice", json=payload, headers=headers)
        assert changed.status_code == 409, changed.text
        assert changed.json()["error_code"] == "INTAKE_FENCE_LOST"
        assert erp_requests.await_count == 0
        async with tenant_session(tenant) as session:
            status, version, case_ledger = (await session.execute(text(
                "SELECT status, checkpoint_version, ledger_json FROM exception_cases WHERE id = :id"
            ), {"id": case_id})).one()
            assert (status, version, case_ledger) == ("INGESTING", 2, before_case["ledger_json"])
            outcome = (await session.execute(text(
                "SELECT outcome FROM idempotency_records "
                "WHERE scope = 'webhook_invoice' AND idempotency_key = :key"
            ), {"key": headers["X-Idempotency-Key"]})).scalar_one()
            assert outcome == "FAILED"
            await session.execute(text(
                "UPDATE exception_cases SET checkpoint_version = 1 WHERE id = :id"
            ), {"id": case_id})

        if prior_erp_outcome is not None:
            erp_key = f"case:{case_id}"
            reserved = await reserve_erp_intent(
                tenant, "erp_resolution", erp_key, {},
                expected_policy_version=1, owner_case_id=str(case_id),
            )
            assert reserved["action"] == "PROCEED_NEW"
            if prior_erp_outcome == "FAILED":
                await complete_idempotency_record(
                    tenant, "erp_resolution", erp_key, {}, "FAILED",
                    attempt_generation=reserved["attempt_generation"],
                )
            unresolved = await client.post("/api/v1/webhooks/erp/invoice", json=payload, headers=headers)
            assert unresolved.status_code == 504, unresolved.text
            assert unresolved.json()["error_code"] == "WEBHOOK_OUTCOME_UNKNOWN"
            assert unresolved.json()["detail"]["erp_idempotency_key"] == erp_key
            detail = await client.get(f"/api/v1/cases/{case_id}", headers=approver)
            assert detail.status_code == 200, detail.text
            assert detail.json()["case_summary"]["status"] == "ESCALATED"
            assert detail.json()["case_summary"]["pause_reason"] == "RECOVERY_REQUIRED"
            assert erp_requests.await_count == 0
            return

        intake = await client.post("/api/v1/webhooks/erp/invoice", json=payload, headers=headers)
        assert intake.status_code == 200, intake.text
        assert intake.json()["case_id"] == str(case_id)
        assert intake.json()["status"] == "HITL_PAUSED"
        decision = {"decision": "APPROVE_POST", "note": "First approver sign-off",
                    "expected_checkpoint_version": 1, "expected_policy_version": 1}
        decision_headers = {**approver, "X-Idempotency-Key": "dec-lock-6006"}
        async with checkpoint_saver(exclusive_thread_id=thread_id) as saver:
            request_count = erp_requests.await_count
            before = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
            busy = await client.post(f"/api/v1/cases/{case_id}/decisions", json=decision, headers=decision_headers)
            assert busy.status_code == 409, busy.text
            assert busy.json()["error_code"] == "CHECKPOINT_WRITER_BUSY"
            assert erp_requests.await_count == request_count
            after = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
            assert before == after
        accepted = await client.post(f"/api/v1/cases/{case_id}/decisions", json=decision, headers=decision_headers)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["decision_outcome"] == "AWAITING_SECOND_APPROVER"


@pytest.mark.parametrize("attesting", [{"not-a-uuid"}, {str(uuid4()).upper()}, {str(uuid4())}])
def test_invalid_attesting_tenant_settings(attesting):
    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(database_url_app="postgresql://unused", jwt_secret_key="j" * 32,
                 legacy_erp_api_key="key", webhook_supplier_attesting_tenant_ids=attesting)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_origin_binding_and_historical_replay_under_row_lock(
    integration_urls, monkeypatch, tmp_path,
):
    from app.db.idempotency_store import reserve_idempotency_key_in_session
    from app.domain.idempotency import compute_request_hash

    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        tid = env["tenants"]["acme-industrial"]
        legacy = {"tenant_id": str(tid), "value": "invoice"}
        current = {**legacy, "supplier_origin": "attested_signed"}
        changed = {**legacy, "supplier_origin": "bearer"}
        old_hash = compute_request_hash(legacy)
        async def reserve(key, payload, historical=None):
            async with tenant_session(tid) as session:
                return await reserve_idempotency_key_in_session(
                    session, tid, "webhook_invoice", key, payload,
                    historical_replay_hash=historical, stale_after_seconds=0,
                )
        assert (await reserve("new-origin", current))["action"] == "PROCEED_NEW"
        assert (await reserve("new-origin", changed, old_hash))["action"] == "CONFLICT_PAYLOAD_MISMATCH"
        await reserve("old-accepted", legacy)
        await complete_idempotency_record(tid, "webhook_invoice", "old-accepted", legacy,
                                          "ACCEPTED", attempt_generation=1, response={"ok": True})
        assert (await reserve("old-accepted", current, old_hash))["action"] == "REPLAY_RETURN_EXISTING"
        for outcome in ("IN_FLIGHT", "FAILED", "UNKNOWN"):
            key = "old-" + outcome
            await reserve(key, legacy)
            if outcome != "IN_FLIGHT":
                await complete_idempotency_record(tid, "webhook_invoice", key, legacy,
                                                  outcome, attempt_generation=1)
            result = await reserve(key, current, old_hash)
            assert result["action"] == "CONFLICT_PAYLOAD_MISMATCH"
            assert result["record"]["outcome"] == outcome
            assert result["attempt_generation"] == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_supplier_provenance_and_origin_replay(integration_urls, monkeypatch, tmp_path):
    async with _live_e2e_harness(integration_urls, monkeypatch, tmp_path) as env:
        client = env["client"]
        tid = str(env["tenants"]["acme-industrial"])
        path = "/api/v1/webhooks/erp/invoice"
        analyst = await env["demo_headers"](client, tenant_slug="acme-industrial", role="analyst")
        body = json.dumps(_valid_webhook_payload(external_invoice_id="INV-ORIGIN"),
                          separators=(",", ":")).encode()
        key = "origin-http"
        async def signed():
            stamp = str(int(time.time()))
            canonical = "\n".join(("POST", path, tid, key, stamp, hashlib.sha256(body).hexdigest()))
            sig = hmac.new(get_settings().webhook_tenant_secrets[tid].encode(),
                           canonical.encode(), hashlib.sha256).hexdigest()
            return await client.post(path, content=body, headers={
                "Content-Type": "application/json", "X-Tenant-ID": tid,
                "X-Idempotency-Key": key, "X-ERP-Timestamp": stamp,
                "X-ERP-Signature": "sha256=" + sig,
            })
        first = await signed()
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "HITL_PAUSED"
        replay = await signed()
        assert replay.status_code == 200 and replay.json()["idempotency_outcome"] == "REPLAY_IGNORED"
        get_settings().webhook_supplier_attesting_tenant_ids.add(tid)
        changed = await signed()
        assert changed.status_code == 409, changed.text
        bearer = await client.post(path, content=body, headers={**analyst,
            "Content-Type": "application/json", "X-Idempotency-Key": key})
        assert bearer.status_code == 409, bearer.text
        key = "origin-attested"
        body = json.dumps(_valid_webhook_payload(
            external_invoice_id="INV-ATTESTED", vendor_name="Renamed Apex Components",
        ), separators=(",", ":")).encode()
        attested = await signed()
        assert attested.status_code == 200, attested.text
        assert attested.json()["status"] == "AUTO_APPROVED"
        assert (await signed()).json()["idempotency_outcome"] == "REPLAY_IGNORED"
        demo = await client.post("/api/v1/simulator/run",
            json={"scenario_id": "clean_3way_auto_approve"},
            headers={**analyst, "X-Idempotency-Key": "origin-demo"})
        assert demo.status_code == 200, demo.text
        assert demo.json()["final_status"] == "AUTO_APPROVED"
