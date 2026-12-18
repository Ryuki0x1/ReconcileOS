"""Compile and invoke the checkpointed reconciliation graph.

Callers must authenticate and authorize tenant/case ownership before either helper.
"""

from typing import Any
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.graph import nodes
from app.graph.state import GraphDependencies, ReconciliationState, make_thread_id
from app.integrations.tracing import graph_trace_context


def build_reconciliation_graph(deps: GraphDependencies, *, checkpointer: Any) -> Any:
    graph = StateGraph(ReconciliationState)

    async def fetch(state: ReconciliationState) -> dict[str, Any]:
        return await nodes.fetch_erp_3way(state, deps)

    async def scan(state: ReconciliationState) -> dict[str, Any]:
        result = nodes.scan_untrusted_text(state, deps)
        if result["injection_status"] != "CLEAN":
            policy = await deps.policy_loader(state["tenant_id"])
            result.update(policy_version=int(policy["version"]), required_approvals=0, pause_reason=result["injection_status"])
        return result

    async def retrieve(state: ReconciliationState) -> dict[str, Any]:
        return await nodes.retrieve_contract_clauses(state, deps)

    async def propose(state: ReconciliationState) -> dict[str, Any]:
        return await nodes.propose_resolution_llm(state, deps)

    async def policy(state: ReconciliationState) -> dict[str, Any]:
        return await nodes.evaluate_deterministic_policy(state, deps)

    async def gate(state: ReconciliationState) -> dict[str, Any]:
        return await nodes.human_approval_gate(state, deps)

    async def post(state: ReconciliationState) -> dict[str, Any]:
        return await nodes.post_erp_resolution(state, deps)

    for name, node in (
        ("ingest_normalize", nodes.ingest_normalize),
        ("fetch_erp_3way", fetch),
        ("scan_untrusted_text", scan),
        ("retrieve_contract_clauses", retrieve),
        ("propose_resolution_llm", propose),
        ("evaluate_deterministic_policy", policy),
        ("human_approval_gate", gate),
        ("post_erp_resolution", post),
        ("finalize_blocked", nodes.finalize_blocked),
        ("finalize_intake_rejection", nodes.finalize_intake_rejection),
        ("finalize_escalated", nodes.finalize_escalated),
    ):
        graph.add_node(name, node)
    graph.add_edge(START, "ingest_normalize")
    graph.add_edge("ingest_normalize", "fetch_erp_3way")
    graph.add_conditional_edges(
        "fetch_erp_3way",
        lambda s: "rejected" if s.get("rejection_outcome") == "erp_match_precision_v1" else "continue",
        {"rejected": "finalize_intake_rejection", "continue": "scan_untrusted_text"},
    )
    graph.add_edge("retrieve_contract_clauses", "propose_resolution_llm")
    graph.add_edge("propose_resolution_llm", "evaluate_deterministic_policy")
    graph.add_conditional_edges(
        "scan_untrusted_text",
        lambda s: "clean" if s["injection_status"] == "CLEAN" else "blocked",
        {"clean": "retrieve_contract_clauses", "blocked": "finalize_blocked"},
    )
    graph.add_conditional_edges(
        "evaluate_deterministic_policy",
        lambda s: s["status"],
        {
            "AUTO_APPROVED": "post_erp_resolution",
            "READY_TO_POST": "post_erp_resolution",
            "HITL_PAUSED": "human_approval_gate",
            "POLICY_BLOCKED": "finalize_blocked",
            "ESCALATED": "finalize_escalated",
        },
    )
    graph.add_edge("human_approval_gate", "evaluate_deterministic_policy")
    for name in ("post_erp_resolution", "finalize_blocked", "finalize_escalated", "finalize_intake_rejection"):
        graph.add_edge(name, END)
    return graph.compile(checkpointer=checkpointer)


async def run_case_workflow(graph: Any, state: ReconciliationState) -> dict[str, Any]:
    config = {
        "configurable": {
            "thread_id": make_thread_id(state["tenant_id"], state["case_id"])
        }
    }

    # Reject non-primitives before LangGraph persists the initial input.
    def check(value: Any) -> None:
        if value is None or isinstance(value, (str, bool, int)):
            return
        if isinstance(value, list):
            for item in value:
                check(item)
            return
        if isinstance(value, dict) and all(isinstance(k, str) for k in value):
            for item in value.values():
                check(item)
            return
        raise TypeError("Graph inputs must contain only primitive values")

    check(state)
    with graph_trace_context():
        result: dict[str, Any] = await graph.ainvoke(state, config=config)
    if result.get("rejection_outcome") == "erp_match_precision_v1":
        # The service can persist this rejection without a checkpoint identity.
        return result
    return await _with_checkpoint_identity(graph, config, result)


async def resume_case_workflow(
    graph: Any, tenant_id: UUID | str, case_id: UUID | str, decision: dict[str, Any],
    *, checkpoint_id: str | None = None, interrupt_id: str | None = None,
) -> dict[str, Any]:
    config = {"configurable": {"thread_id": make_thread_id(tenant_id, case_id)}}
    if (checkpoint_id is None) != (interrupt_id is None):
        raise ValueError("checkpoint and interrupt identities must be supplied together")
    if checkpoint_id is not None:
        config["configurable"]["checkpoint_id"] = checkpoint_id
    # No conversion before validation: financial floats must never be accepted.
    from app.domain.idempotency import compute_request_hash

    compute_request_hash(decision)
    with graph_trace_context():
        result: dict[str, Any] = await graph.ainvoke(
            Command(resume={interrupt_id: decision} if interrupt_id else decision), config=config
        )
    config["configurable"].pop("checkpoint_id", None)
    return await _with_checkpoint_identity(graph, config, result)


async def _with_checkpoint_identity(graph: Any, config: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    snapshot = await graph.aget_state(config)
    pending = [item for task in snapshot.tasks for item in task.interrupts]
    if not pending:
        pending = list(result.get("__interrupt__", ()))
    return {**result, "checkpoint_id": snapshot.config.get("configurable", {}).get("checkpoint_id"),
            "interrupt_id": getattr(pending[0], "id", None) if pending else None}
