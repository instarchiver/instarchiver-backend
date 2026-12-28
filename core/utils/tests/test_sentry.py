from core.utils.sentry import build_traces_sampler


def test_traces_sampler_drops_health_prometheus_and_static_wsgi():
    sampler = build_traces_sampler(0.05)

    assert sampler({"wsgi_environ": {"PATH_INFO": "/health/"}}) == 0.0
    assert sampler({"wsgi_environ": {"PATH_INFO": "/prometheus/metrics"}}) == 0.0
    assert sampler({"wsgi_environ": {"PATH_INFO": "/static/css/project.css"}}) == 0.0


def test_traces_sampler_drops_health_prometheus_and_static_asgi():
    sampler = build_traces_sampler(0.05)

    assert sampler({"asgi_scope": {"path": "/health/"}}) == 0.0
    assert sampler({"asgi_scope": {"path": "/prometheus/metrics"}}) == 0.0
    assert sampler({"asgi_scope": {"path": "/static/admin/css/base.css"}}) == 0.0


def test_traces_sampler_samples_api_and_celery_at_configured_rate():
    expected_rate = 0.05
    sampler = build_traces_sampler(expected_rate)

    assert sampler({"asgi_scope": {"path": "/instagram/stories/"}}) == expected_rate
    assert sampler({"celery_job": {"task": "instagram.tasks.story"}}) == expected_rate


def test_traces_sampler_ignores_parent_sampled_header():
    expected_rate = 0.05
    sampler = build_traces_sampler(expected_rate)

    assert (
        sampler(
            {
                "asgi_scope": {"path": "/instagram/stories/"},
                "parent_sampled": True,
            },
        )
        == expected_rate
    )
    assert (
        sampler(
            {
                "wsgi_environ": {"PATH_INFO": "/health/"},
                "parent_sampled": True,
            },
        )
        == 0.0
    )
    assert (
        sampler(
            {
                "asgi_scope": {"path": "/static/css/project.css"},
                "parent_sampled": True,
            },
        )
        == 0.0
    )
