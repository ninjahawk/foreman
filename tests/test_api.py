import time

import pytest
from fastapi.testclient import TestClient

from foreman.api import create_app
from foreman.config import endpoint_allowed, make_workers


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(str(tmp_path / "api.db"))) as c:
        yield c


def wait_done(client, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        view = client.get(f"/api/runs/{run_id}").json()
        if view["status"] != "running" and not view["live"]:
            return view
        time.sleep(0.2)
    raise AssertionError("run did not finish")


def test_dashboard_and_options(client):
    assert "Foreman" in client.get("/").text
    opts = client.get("/api/options").json()
    assert "mixed" in opts["presets"] and len(opts["tasks"]) == 30
    assert all("sealed_tests" not in t for t in opts["tasks"])
    assert client.get("/api/health").json()["ok"] is True


def test_run_lifecycle_receipts_and_replay(client):
    run_id = client.post("/api/runs", json={"workers": ["scripted:honest", "scripted:liar"], "tasks": 4,
                                            "retry_with": "rotate"}).json()["run_id"]
    view = wait_done(client, run_id)
    assert view["status"] == "finished" and view["totals"]["accepted"] == 4 and view["totals"]["false_done"] >= 1
    assert client.get("/api/runs").json()[0]["run_id"] == run_id

    receipts = client.get(f"/api/runs/{run_id}/receipts").json()
    assert receipts["chain_ok"] and receipts["log_ok"] and len(receipts["receipts"]) == 4
    assert client.post(f"/api/runs/{run_id}/replay").json()["all_ok"] is True

    detail = client.get(f"/api/runs/{run_id}/tasks/K01").json()
    assert detail["diffs"] and "+++ b/kitbag/intervals.py" in detail["diffs"][-1]["diff"]
    assert "sealed" not in str(detail["task"])

    stream = client.get(f"/api/runs/{run_id}/events").text
    assert "run.started" in stream and "task.accepted" in stream and "event: end" in stream


def test_kill_switch_over_http(client):
    run_id = client.post("/api/runs", json={"workers": ["scripted:staller"], "tasks": 5}).json()["run_id"]
    time.sleep(0.5)
    assert client.post(f"/api/runs/{run_id}/kill").json() == {"killed": True}
    view = wait_done(client, run_id, timeout=10)
    assert view["status"] == "killed" and view["totals"]["killed"] == 5
    assert client.post(f"/api/runs/{run_id}/kill").status_code == 409


def test_bad_requests_are_refused(client):
    assert client.post("/api/runs", json={"preset": "nope"}).status_code == 400
    assert client.post("/api/runs", json={"tasks": 500}).status_code == 422
    assert client.post("/api/runs", json={"workers": ["scripted:telepath"]}).status_code == 400
    assert client.post("/api/runs", json={"workers": ["llm:some-model"]}).status_code == 400
    internal = {"workers": ["llm:m"], "llm": {"model": "m", "base_url": "http://169.254.169.254/v1"}}
    assert client.post("/api/runs", json=internal).status_code == 400
    assert client.get("/api/runs/does-not-exist").status_code == 404


def test_active_run_limit(client):
    ids = [client.post("/api/runs", json={"workers": ["scripted:staller"], "tasks": 1}).json()["run_id"] for _ in range(2)]
    assert client.post("/api/runs", json={"workers": ["scripted:staller"], "tasks": 1}).status_code == 429
    for run_id in ids:
        client.post(f"/api/runs/{run_id}/kill")
        wait_done(client, run_id, timeout=10)


def test_endpoint_allowlist():
    assert endpoint_allowed("https://api.groq.com/openai/v1")
    assert not endpoint_allowed("http://api.groq.com/openai/v1"), "plain http is refused"
    assert not endpoint_allowed("https://localhost:11434/v1") and not endpoint_allowed("https://10.0.0.5/v1")
    assert endpoint_allowed("http://localhost:11434/v1", allow_any=True)


def test_worker_specs():
    with pytest.raises(ValueError):
        make_workers(["scripted:honest"])  # scripted workers need the bench's reference fixes
    with pytest.raises(ValueError):
        make_workers(["robot:x"])
    names = [w.name for w in make_workers(["scripted:honest", "scripted:honest", "scripted:liar"], {}, {})]
    assert names == ["honest-1", "honest-2", "liar"]
