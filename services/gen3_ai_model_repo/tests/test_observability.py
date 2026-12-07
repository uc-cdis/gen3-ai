"""Regression tests for Model Repo observability initialization."""

from fastapi import FastAPI

import gen3_ai_model_repo.main as main
from gen3_ai_model_repo import config


def test_observability_uses_deployment_name_and_profiling_precedes_tracing(monkeypatch):
    """Profiling and tracing share the Kubernetes deployment identity in order."""
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr(main, "configure_logging", lambda: calls.append(("logging", "")))
    monkeypatch.setattr(main, "configure_profiling", lambda name: calls.append(("profiling", name)))
    monkeypatch.setattr(main, "configure_tracing", lambda app, name: calls.append(("tracing", name)))

    main.get_app()

    assert config.DEPLOYMENT_SERVICE_NAME == "gen3-ai-model-repo"
    assert calls[:3] == [
        ("logging", ""),
        ("profiling", "gen3-ai-model-repo"),
        ("tracing", "gen3-ai-model-repo"),
    ]


def test_shared_request_metrics_middleware_is_registered_once(monkeypatch):
    """Model Repo delegates request counting to exactly one shared middleware."""
    calls = []

    def record_registration(app: FastAPI, metrics, **kwargs):
        calls.append((app, metrics, kwargs))

    monkeypatch.setattr(main, "add_request_metrics_middleware", record_registration)

    app = main.get_app()

    assert len(calls) == 1
    assert calls[0][0] is app
    assert calls[0][2]["counter_name"] == main.API_REQUESTS_COUNTER


def test_disabled_profiling_and_tracing_configuration_requires_no_collector(monkeypatch):
    """Disabled signals pass no collector work through the service startup path."""
    calls = []

    monkeypatch.setattr(main, "configure_profiling", lambda name: calls.append(("profiling", name)))
    monkeypatch.setattr(main, "configure_tracing", lambda app, name: calls.append(("tracing", name)))
    monkeypatch.setattr(config, "ENABLE_CONTINUOUS_PROFILING", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_OPENTELEMETRY_TRACES", False)
    main.get_app()

    assert calls == [("profiling", "gen3-ai-model-repo"), ("tracing", "gen3-ai-model-repo")]
