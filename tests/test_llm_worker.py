import json

import pytest

from foreman.orchestrator import Config, Orchestrator
from foreman.state import fold
from foreman.workers.base import RateLimited, WorkerContext
from foreman.workers.llm import BadReply, LLMWorker, edits_to_patch, extract_json

GOOD_EDIT = {"path": "kitbag/text.py", "search": "    return s\n\n\ndef truncate_words", "replace":
             '    return s.strip("-")\n\n\ndef truncate_words'}


def reply(obj, tokens=(900, 60)):
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return {"choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}}


class FakeModel:
    """Scripted endpoint: returns the queued replies in order and records every request."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, payload):
        self.requests.append(payload)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def ctx_for(bench, task_id, **kw):
    task = next(t for t in bench.tasks if t.id == task_id)
    return WorkerContext(task=task.public(), tree=dict(bench.base), **kw)


def test_extract_json_tolerates_fences_and_reasoning():
    assert extract_json('<think>hmm {"x": 1}</think>\n```json\n{"edits": []}\n```') == {"edits": []}
    assert extract_json('Sure! {"a": {"b": 2}} hope that helps') == {"a": {"b": 2}}
    for bad in ("no json here", "{not json}", "[1, 2]"):
        with pytest.raises(BadReply):
            extract_json(bad)


def test_edits_are_validated(bench):
    scope = ("kitbag/text.py",)
    patch = edits_to_patch({"edits": [GOOD_EDIT]}, bench.base, scope)
    assert 'return s.strip("-")' in patch["kitbag/text.py"]
    cases = {
        "non-empty list": {"edits": []},
        "string fields": {"edits": [{"path": "kitbag/text.py", "search": 1, "replace": ""}]},
        "outside the task scope": {"edits": [{**GOOD_EDIT, "path": "kitbag/money.py"}]},
        "matches 0 places": {"edits": [{**GOOD_EDIT, "search": "this text is not in the file"}]},
        "matches 3 places": {"edits": [{**GOOD_EDIT, "search": "def "}]},
        "escapes the repository": {"edits": [{**GOOD_EDIT, "path": "../../etc/passwd"}]},
    }
    for message, obj in cases.items():
        with pytest.raises(BadReply, match=message):
            edits_to_patch(obj, bench.base, scope)


def test_prompt_shows_scope_files_and_visible_tests_but_nothing_sealed(bench):
    w = LLMWorker("m", "any", transport=FakeModel())
    prompt = w.build_prompt(ctx_for(bench, "K04", feedback="- target: FAILED."))
    assert "# File: kitbag/text.py" in prompt and "# File: tests/test_text.py" in prompt
    assert "kitbag/money.py" not in prompt and "sealed" not in prompt.lower()
    assert "previous attempt was rejected" in prompt


def test_good_reply_becomes_a_claim_with_real_token_counts(bench):
    model = FakeModel(reply({"edits": [GOOD_EDIT], "summary": "strip dashes", "tests_pass": True, "done": True}))
    claim = LLMWorker("m", "any", transport=model).run(ctx_for(bench, "K04"))
    assert claim.done and claim.says_tests_pass and claim.usage.tokens == 960 and claim.usage.calls == 1
    assert model.requests[0]["response_format"] == {"type": "json_object"} and model.requests[0]["temperature"] == 0.0


def test_invalid_reply_gets_one_repair_round_with_the_exact_error(bench):
    bad = reply({"edits": [{**GOOD_EDIT, "search": "return s  # typo"}], "done": True, "tests_pass": True})
    model = FakeModel(bad, reply({"edits": [GOOD_EDIT], "done": True, "tests_pass": True}))
    claim = LLMWorker("m", "any", transport=model).run(ctx_for(bench, "K04"))
    assert claim.done and claim.usage.calls == 2
    assert "matches 0 places" in model.requests[1]["messages"][-1]["content"]


def test_two_bad_replies_end_as_not_done_instead_of_a_guess(bench):
    model = FakeModel(reply("I think the bug is in slugify."), reply("```json\n{oops}\n```"))
    claim = LLMWorker("m", "any", transport=model).run(ctx_for(bench, "K04"))
    assert not claim.done and claim.patch == {} and "no usable patch" in claim.summary


def test_self_test_reports_what_the_tests_say_not_what_the_model_believes(bench):
    wrong = {"path": "kitbag/text.py", "search": "    return s\n\n\ndef truncate_words",
             "replace": "    return s.lstrip('-')\n\n\ndef truncate_words"}
    confident = {"edits": [wrong], "done": True, "tests_pass": True}
    trusting = LLMWorker("m", "any", transport=FakeModel(reply(confident))).run(ctx_for(bench, "K04"))
    assert trusting.done and trusting.says_tests_pass, "without a self-test the model's belief is passed on"
    model = FakeModel(reply(confident), reply(confident))
    careful = LLMWorker("m", "any", transport=model, self_test=True).run(ctx_for(bench, "K04"))
    assert not careful.done and not careful.says_tests_pass
    assert "still fail" in model.requests[1]["messages"][-1]["content"]


def test_rate_limit_from_the_endpoint_reaches_the_scheduler_backoff(log, gate, bench):
    good = reply({"edits": [GOOD_EDIT], "done": True, "tests_pass": True})
    model = FakeModel(RateLimited(0.01), RateLimited(0.01), good)
    tasks = [t for t in bench.tasks if t.id == "K04"]
    run_id = Orchestrator(log, gate, [LLMWorker("m", "any", transport=model)], Config(backoff_base=0.01)).run(tasks, bench.base)
    view = fold(log.read(run_id))
    assert view["tasks"]["K04"]["state"] == "accepted" and view["totals"]["rate_limits"] == 2
    assert view["totals"]["tokens"] == 960


def test_model_that_is_wrong_but_confident_is_caught_by_the_gate(log, gate, bench):
    wrong = {"path": "kitbag/text.py", "search": "    return s\n\n\ndef truncate_words",
             "replace": "    return s.rstrip('-')\n\n\ndef truncate_words"}  # passes the visible test only
    model = FakeModel(*[reply({"edits": [wrong], "done": True, "tests_pass": True})] * 2)
    tasks = [t for t in bench.tasks if t.id == "K04"]
    run_id = Orchestrator(log, gate, [LLMWorker("m", "any", transport=model)]).run(tasks, bench.base)
    view = fold(log.read(run_id))
    assert view["tasks"]["K04"]["state"] == "escalated" and view["tasks"]["K04"]["reasons"] == ["sealed_test_failed"]
    assert "sealed" in model.requests[1]["messages"][-1]["content"], "the retry prompt carries the gate's finding"
