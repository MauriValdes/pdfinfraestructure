import asyncio
import json

import pytest

from scripts.offline_admin import build_operator_callbacks


REPORT = {
    "report_id": "report-123",
    "items": [
        {
            "candidate_id": "candidate-456",
            "identity_hash": "hash-789",
            "classification": "complete_recoverable",
            "reason": "verified identity",
            "permitted_action": "associate_complete",
        }
    ],
}


def test_operator_presenter_displays_candidate_identity_and_permitted_action():
    output = []
    present, _approve = build_operator_callbacks(
        input_fn=lambda _prompt: "DECLINE report-123 candidate-456 associate_complete",
        output_fn=output.append,
    )

    asyncio.run(present(REPORT))

    rendered = json.loads(output[0])
    candidate = rendered["items"][0]
    assert rendered["report_id"] == "report-123"
    assert candidate["candidate_id"] == "candidate-456"
    assert candidate["identity_hash"] == "hash-789"
    assert candidate["permitted_action"] == "associate_complete"


def test_operator_approval_is_bound_to_one_report_candidate_and_action():
    output = []
    present, approve = build_operator_callbacks(
        input_fn=lambda prompt: (
            output.append(prompt)
            or "APPROVE report-123 candidate-456 associate_complete"
        ),
        output_fn=output.append,
    )
    asyncio.run(present(REPORT))

    result = asyncio.run(
        approve(
            "report-123",
            REPORT["items"][0],
            "associate_complete",
        )
    )

    assert result is True
    assert "candidate-456" in output[-1]
    assert "associate_complete" in output[-1]


def test_operator_can_decline_one_exact_candidate_without_approving_anything():
    _present, approve = build_operator_callbacks(
        input_fn=lambda _prompt: (
            "DECLINE report-123 candidate-456 associate_complete"
        ),
        output_fn=lambda _message: None,
    )

    result = asyncio.run(
        approve("report-123", REPORT["items"][0], "associate_complete")
    )

    assert result is False


@pytest.mark.parametrize(
    "token",
    [
        "",
        "APPROVE",
        "APPROVE report-123 candidate-other associate_complete",
        "APPROVE report-other candidate-456 associate_complete",
        "APPROVE report-123 candidate-456 delete_partial",
        "APPROVE report-123 candidate-456 associate_complete extra",
        "APPROVE report-123 candidate-456 associate_complete; APPROVE ALL",
    ],
)
def test_operator_rejects_absent_malformed_ambiguous_or_mismatched_approval(token):
    _present, approve = build_operator_callbacks(
        input_fn=lambda _prompt: token,
        output_fn=lambda _message: None,
    )

    with pytest.raises((EOFError, ValueError)):
        asyncio.run(
            approve(
                "report-123",
                REPORT["items"][0],
                "associate_complete",
            )
        )


def test_operator_approval_token_cannot_be_reused():
    _present, approve = build_operator_callbacks(
        input_fn=lambda _prompt: (
            "APPROVE report-123 candidate-456 associate_complete"
        ),
        output_fn=lambda _message: None,
    )

    async def approve_twice():
        first = await approve(
            "report-123", REPORT["items"][0], "associate_complete"
        )
        with pytest.raises(ValueError, match="reused"):
            await approve(
                "report-123", REPORT["items"][0], "associate_complete"
            )
        return first

    assert asyncio.run(approve_twice()) is True
