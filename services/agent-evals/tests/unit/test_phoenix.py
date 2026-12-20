import json

import pytest
from agent_evals.cli import main
from agent_evals.phoenix import PhoenixError, Settings, publish_saved


def test_publish_needs_only_phoenix_credentials(tmp_path):
    path = tmp_path / "evals.json"
    path.write_text(json.dumps({"phoenix_api_key": "test-key"}))  # pragma: allowlist secret
    assert Settings.load(path, running=False).url == "http://127.0.0.1:6006"
    with pytest.raises(PhoenixError, match="anthropic_api_key"):
        Settings.load(path, running=True)


def test_settings_reject_credentials_embedded_in_url(tmp_path):
    path = tmp_path / "evals.json"
    invalid_url = f"http://user:{'secret'}@localhost"
    path.write_text(json.dumps({"phoenix_url": invalid_url}))
    with pytest.raises(PhoenixError, match="phoenix_url") as error:
        Settings.load(path, running=False)
    assert "secret@" not in str(error.value)


def test_publish_requires_a_saved_bundle(tmp_path):
    with pytest.raises(PhoenixError, match="saved Phoenix"):
        publish_saved(tmp_path, None)


def test_legacy_run_still_requires_suite_and_model(capsys):
    with pytest.raises(SystemExit) as error:
        main(["run"])
    assert error.value.code == 2
    assert "--suite" in capsys.readouterr().err


def test_phoenix_preflight_refuses_invalid_key_before_model(monkeypatch, capsys):
    import httpx
    from agent_evals import phoenix

    settings = Settings("http://phoenix.test", "invalid-phoenix-key", "private-model-key")
    monkeypatch.setattr(Settings, "load", lambda **kwargs: settings)

    def reject(request):
        assert request.headers["authorization"] == "Bearer invalid-phoenix-key"
        assert "private-model-key" not in str(request.headers)
        return httpx.Response(401, text="invalid-phoenix-key")

    client = phoenix.phoenix_client
    monkeypatch.setattr(
        phoenix,
        "phoenix_client",
        lambda settings: client(settings, transport=httpx.MockTransport(reject)),
    )

    def unexpected_model(*args, **kwargs):
        pytest.fail("A failed preflight must not build the model")

    monkeypatch.setattr("agent.models.adapters.build_chat_model", unexpected_model)
    assert main(["run", "--phoenix"]) == 1
    error = capsys.readouterr().err
    assert "Phoenix rejected the API key" in error
    assert "invalid-phoenix-key" not in error
    assert "private-model-key" not in error


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_run_saves_redacted_bundle_when_trace_upload_fails(
    monkeypatch, tmp_path, capsys, caplog, provider
):
    import base64

    import httpx
    from agent.models.scripted import ScriptedChatModel, answer
    from agent_evals import phoenix
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    settings = Settings(
        "http://phoenix.test",
        "mock-px-private-value",
        "mock-model-private-value" if provider == "anthropic" else None,
        "mock-openai-private-value" if provider == "openai" else None,
    )
    model_key = settings.anthropic_key or settings.openai_key
    monkeypatch.setattr(Settings, "load", lambda **kwargs: settings)
    factories = []

    def make_model(_entry, *, client):
        assert client.api_key == model_key
        assert _entry.adapter == provider
        factories.append(client)
        return ScriptedChatModel([answer(f"Echo {model_key}.")] * 20)

    monkeypatch.setattr("agent.models.adapters.build_chat_model", make_model)

    def serve(request):
        assert request.headers["authorization"] == "Bearer mock-px-private-value"
        assert model_key.encode() not in request.content
        if request.url.path == "/v1/datasets":
            return httpx.Response(200, json={"data": []})
        if request.url.path == "/v1/datasets/upload":
            return httpx.Response(200, json={"data": {"dataset_id": "dataset"}})
        if request.url.path.endswith("/examples"):
            return httpx.Response(200, json={"data": {"version_id": "version", "examples": []}})
        if request.url.path.endswith("/experiments"):
            return httpx.Response(
                200,
                json={
                    "data": (
                        []
                        if request.method == "GET"
                        else {
                            "id": "experiment",
                            "project_name": "project",
                            "dataset_version_id": "version",
                        }
                    )
                },
            )
        assert request.url.path == "/v1/traces"
        return httpx.Response(503, text=settings.phoenix_key)

    client = phoenix.phoenix_client
    monkeypatch.setattr(
        phoenix,
        "phoenix_client",
        lambda settings: client(settings, transport=httpx.MockTransport(serve)),
    )
    args = ["run", "--phoenix", "--out", str(tmp_path)]
    if provider == "openai":
        args += ["--model", "openai:gpt-6-luna"]
    assert main(args) == 1
    (run_dir,) = tmp_path.iterdir()
    assert (run_dir / "summary.md").exists()
    bundle = json.loads((run_dir / phoenix.BUNDLE).read_text())
    (suite,) = bundle["suites"]
    payload = ExportTraceServiceRequest.FromString(base64.b64decode(suite["otlp"]))
    spans = [span for rs in payload.resource_spans for ss in rs.scope_spans for span in ss.spans]
    roots = {span.trace_id.hex(): span for span in spans if span.name == "eval.case"}
    assert roots.keys() == {row["trace_id"] for row in suite["runs"]}
    assert any(span.parent_span_id == roots[span.trace_id.hex()].span_id for span in spans)
    assert len(factories) == 1
    captured = capsys.readouterr()
    assert "agent-evals publish" in captured.err
    for secret in (settings.phoenix_key, model_key):
        assert secret not in captured.err + captured.out + caplog.text
        assert secret.encode() not in payload.SerializeToString()
        assert all(secret not in path.read_text() for path in run_dir.iterdir())


def test_openai_phoenix_settings_require_only_selected_provider_and_judge(tmp_path):
    path = tmp_path / "evals.json"
    path.write_text(
        json.dumps(
            {
                "phoenix_api_key": "fake-phoenix",  # pragma: allowlist secret
                "openai_api_key": "fake-openai",  # pragma: allowlist secret
            }
        )
    )
    settings = Settings.load(path, running=True, provider="openai")
    assert settings.openai_key == "fake-openai"
    assert settings.anthropic_key is None
    with pytest.raises(PhoenixError, match="anthropic_api_key"):
        Settings.load(path, running=True, provider="openai", anthropic_judge=True)
