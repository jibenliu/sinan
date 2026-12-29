"""Phase-1 instruction prompt construction for managed node turns."""

from __future__ import annotations

from typing import Any, Callable


def _object_refs(clauses: list[dict[str, Any]]) -> list[str]:
    refs: list[str] = []
    for clause in clauses:
        if isinstance(clause, dict) and isinstance(
            clause.get("objectRef"),
            str,
        ):
            refs.append(clause["objectRef"])
    return refs


def build_instruction_provider(
    coordinator: Any,
) -> Callable[[dict[str, Any], dict[str, Any], Any], str]:
    """Build a phase-1 prompt from the task's goal and command kind.

    The phase-1 coordinator does not resolve external instruction references.
    The runner therefore treats ``goal.instructionRef`` as the instruction
    text and includes the goal's allow/deny/acceptance clauses for scope.
    """

    def provider(
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: Any,
    ) -> str:
        task = coordinator.get_task(claim["taskId"])
        goal = task.get("goal") or {}
        instruction = str(task.get("acceptanceRequirement") or goal.get("instructionRef") or "")
        allow = _object_refs(goal.get("allow") or [])
        deny = _object_refs(goal.get("deny") or [])
        acceptance = goal.get("acceptanceRefs") or []
        kind = command.get("kind")
        if kind == "CORRECT":
            lead = (
                "The correction approval was granted. Re-check the current "
                "workspace against the task and fix any remaining issues."
            )
        elif kind == "RETURN_FOR_REVISION":
            lead = (
                "Revise the candidate according to the acceptance feedback "
                "and return an updated result."
            )
        else:
            lead = "Execute the assigned task inside the isolated workspace."
        return (
            f"{lead}\n\n"
            f"Task instruction:\n{instruction}\n\n"
            f"Allowed objects: {', '.join(allow) or '(none specified)'}\n"
            f"Denied objects: {', '.join(deny) or '(none)'}\n"
            f"Acceptance refs: {', '.join(acceptance) or '(none)'}\n\n"
            "Work only inside the assigned isolated workspace. Do not modify "
            "paths outside the allowed scope. When finished, summarize the "
            "changes you made."
        )

    return provider
