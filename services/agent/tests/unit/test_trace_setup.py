from agent.observability.tracing import otlp_provider


def test_no_endpoint_means_no_export(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    assert otlp_provider("agent") is None


def test_disabled_sdk_means_no_export_even_with_endpoint(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:6006")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert otlp_provider("agent") is None
