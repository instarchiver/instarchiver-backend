from collections.abc import Callable
from typing import Any

IGNORED_TRACE_PATHS = ("/health/", "/prometheus/", "/static/", "/docs/", "/schema/")
IGNORED_TRACE_EXACT_PATHS = ("/docs", "/schema")


def build_traces_sampler(sample_rate: float) -> Callable[[dict[str, Any]], float]:
    """Return a Sentry traces_sampler that drops noisy infra and docs paths.

    Ignores incoming parent_sampled decisions so client sentry-trace headers
    cannot force 100% tracing on backend requests.
    """

    def traces_sampler(sampling_context: dict[str, Any]) -> float:
        wsgi_environ = sampling_context.get("wsgi_environ") or {}
        asgi_scope = sampling_context.get("asgi_scope") or {}
        path = wsgi_environ.get("PATH_INFO") or asgi_scope.get("path") or ""
        if path in IGNORED_TRACE_EXACT_PATHS or any(
            path.startswith(prefix) for prefix in IGNORED_TRACE_PATHS
        ):
            return 0.0
        return sample_rate

    return traces_sampler
