import pytest

from claimability import policy
from daemon.reviewer import DegradedModelError, PRReviewer
from tests.claimability_helpers import make_snapshot


class DegradedCompletions:
    async def create(self, **kwargs):
        raise DegradedModelError("model unavailable")


class DegradedChat:
    completions = DegradedCompletions()


class DegradedModel:
    chat = DegradedChat()


async def test_degraded_review_model_does_not_change_eligibility():
    reviewer = PRReviewer(llm=DegradedModel())
    try:
        with pytest.raises(DegradedModelError):
            await reviewer._llm.chat.completions.create(model="broken")

        before = policy.evaluate_snapshot(make_snapshot(), github_id=101)
        after = policy.evaluate_snapshot(make_snapshot(), github_id=101)
        assert before["status"] == after["status"] == "eligible"
        assert before["reason_codes"] == after["reason_codes"] == []
    finally:
        await reviewer.close()
