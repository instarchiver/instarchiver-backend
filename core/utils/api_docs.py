"""Build and serve pre-rendered OpenAPI schema and Swagger UI files."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from django.conf import settings
from django.http import HttpRequest
from django.http import HttpResponse
from django.http import HttpResponseNotFound
from django.http.request import MediaType
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

if TYPE_CHECKING:
    from wsgiref.headers import Headers

SCHEMA_FORMATS = {
    "yaml": ("schema.yaml", "application/vnd.oai.openapi; charset=utf-8", "yaml"),
    "json": ("schema.json", "application/vnd.oai.openapi+json", "json"),
}
SCHEMA_ACCEPT_CANDIDATES = (
    (
        "application/vnd.oai.openapi",
        "yaml",
        "application/vnd.oai.openapi; charset=utf-8",
    ),
    ("application/yaml", "yaml", "application/yaml; charset=utf-8"),
    ("application/vnd.oai.openapi+json", "json", "application/vnd.oai.openapi+json"),
    ("application/json", "json", "application/json"),
)
CACHE_CONTROL_HEADER = "public, max-age=60"


def add_static_docs_headers(headers: Headers, path: str, url: str) -> None:
    """Set clickjacking protection on static HTML docs served by WhiteNoise."""
    if path.endswith(".html"):
        headers["X-Frame-Options"] = "DENY"


def _get_csrf_header_name() -> str:
    header_name = settings.CSRF_HEADER_NAME
    if header_name.startswith("HTTP_"):
        header_name = header_name[5:]
    return header_name.replace("_", "-")


def _dump_ui_config(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, indent=2)


def _parse_accept_header(accept_header: str | None) -> list[MediaType]:
    raw_header = "*/*" if accept_header is None else accept_header
    accepted: list[MediaType] = []
    for raw_token in raw_header.split(","):
        token = raw_token.strip()
        if not token:
            continue
        media_type = MediaType(token)
        if not media_type.main_type or not media_type.sub_type:
            continue
        if media_type.main_type == "*" and media_type.sub_type != "*":
            continue
        accepted.append(media_type)
    return accepted


def _match_specificity(
    media_type: MediaType,
    cand_main: str,
    cand_sub: str,
) -> int | None:
    if media_type.main_type == "*" and media_type.sub_type == "*":
        return 0
    if media_type.main_type == cand_main and media_type.sub_type == "*":
        return 1
    if media_type.main_type == cand_main and media_type.sub_type == cand_sub:
        return 2
    return None


def _negotiate_schema_format(accept_header: str | None) -> tuple[str, str] | None:
    accepted = _parse_accept_header(accept_header)
    if not accepted:
        return None

    best_choice: tuple[float, int, int, str, str] | None = None
    for index, (candidate, fmt, content_type) in enumerate(SCHEMA_ACCEPT_CANDIDATES):
        cand_main, cand_sub = candidate.split("/")
        matches = [
            (spec, mt.quality)
            for mt in accepted
            if (spec := _match_specificity(mt, cand_main, cand_sub)) is not None
        ]
        if not matches:
            continue

        best_specificity, best_quality = max(matches)
        if best_quality <= 0:
            continue

        score = (best_quality, best_specificity, -index, fmt, content_type)
        if best_choice is None or score[:3] > best_choice[:3]:
            best_choice = score

    return None if best_choice is None else (best_choice[3], best_choice[4])


def _read_static_doc(filename: str) -> bytes | None:
    docs_root = settings.STATIC_DOCS_DIR
    if not docs_root:
        return None
    file_path = Path(docs_root) / "docs" / filename
    if not file_path.is_file():
        return None
    return file_path.read_bytes()


def _build_file_response(
    request: HttpRequest,
    data: bytes,
    content_type: str,
    headers: dict[str, str],
) -> HttpResponse:
    response_headers = {**headers, "Content-Length": str(len(data))}
    body = b"" if request.method == "HEAD" else data
    return HttpResponse(body, content_type=content_type, headers=response_headers)


@method_decorator(csrf_exempt, name="dispatch")
class StaticDocsView(View):
    """Serve the pre-rendered Swagger UI HTML when WhiteNoise does not match."""

    http_method_names = ["get", "head", "options"]

    def get(self, request: HttpRequest) -> HttpResponse:
        data = _read_static_doc("index.html")
        if data is None:
            return HttpResponseNotFound()
        return _build_file_response(
            request,
            data,
            content_type="text/html; charset=utf-8",
            headers={"Cache-Control": CACHE_CONTROL_HEADER},
        )


@method_decorator(csrf_exempt, name="dispatch")
class StaticSchemaView(View):
    """Serve pre-rendered OpenAPI YAML or JSON with format and Accept negotiation."""

    http_method_names = ["get", "head", "options"]

    def get(self, request: HttpRequest) -> HttpResponse:
        fmt_param = request.GET.get("format")
        if fmt_param:
            spec = SCHEMA_FORMATS.get(fmt_param)
            if spec is None:
                return HttpResponseNotFound()
            filename, content_type, suffix = spec
        else:
            negotiated = _negotiate_schema_format(request.headers.get("Accept"))
            if negotiated is None:
                return HttpResponse(status=406, headers={"Vary": "Accept"})
            fmt, content_type = negotiated
            filename, _, suffix = SCHEMA_FORMATS[fmt]

        data = _read_static_doc(filename)
        if data is None:
            return HttpResponseNotFound()

        title = settings.SPECTACULAR_SETTINGS.get("TITLE") or "schema"
        return _build_file_response(
            request,
            data,
            content_type=content_type,
            headers={
                "Content-Disposition": f'inline; filename="{title}.{suffix}"',
                "Cache-Control": CACHE_CONTROL_HEADER,
                "Vary": "Accept",
            },
        )


def build_static_api_docs(output_dir: Path | None = None) -> Path:
    """Generate static Swagger UI and OpenAPI files plus gzip siblings."""
    # Keep build-only imports lazy so production settings can import
    # add_static_docs_headers before django.setup() runs.
    from django.template.loader import render_to_string  # noqa: PLC0415
    from drf_spectacular.renderers import OpenApiJsonRenderer  # noqa: PLC0415
    from drf_spectacular.renderers import OpenApiYamlRenderer  # noqa: PLC0415
    from drf_spectacular.settings import spectacular_settings  # noqa: PLC0415
    from drf_spectacular.validation import validate_schema  # noqa: PLC0415
    from drf_spectacular.views import SpectacularSwaggerView  # noqa: PLC0415
    from whitenoise.compress import Compressor  # noqa: PLC0415

    generator = spectacular_settings.DEFAULT_GENERATOR_CLASS()
    schema = generator.get_schema(request=None, public=True)
    validate_schema(schema)

    docs_root = output_dir if output_dir is not None else settings.STATIC_DOCS_DIR
    if not docs_root:
        msg = "STATIC_DOCS_DIR is not configured."
        raise ValueError(msg)
    target_root = Path(docs_root)
    docs_dir = target_root / "docs"
    if docs_dir.exists():
        shutil.rmtree(docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)

    yaml_bytes = OpenApiYamlRenderer().render(schema, renderer_context={})
    json_bytes = OpenApiJsonRenderer().render(schema, renderer_context={})

    swagger_context = {
        "title": spectacular_settings.TITLE,
        "swagger_ui_css": SpectacularSwaggerView._swagger_ui_resource(  # noqa: SLF001
            "swagger-ui.css",
        ),
        "swagger_ui_bundle": SpectacularSwaggerView._swagger_ui_resource(  # noqa: SLF001
            "swagger-ui-bundle.js",
        ),
        "swagger_ui_standalone": SpectacularSwaggerView._swagger_ui_resource(  # noqa: SLF001
            "swagger-ui-standalone-preset.js",
        ),
        "favicon_href": SpectacularSwaggerView._swagger_ui_favicon(),  # noqa: SLF001
        "schema_url": "/docs/schema.json",
        "settings": _dump_ui_config(spectacular_settings.SWAGGER_UI_SETTINGS),
        "oauth2_config": _dump_ui_config(
            spectacular_settings.SWAGGER_UI_OAUTH2_CONFIG,
        ),
        "template_name_js": "drf_spectacular/swagger_ui.js",
        "script_url": None,
        "csrf_header_name": _get_csrf_header_name(),
        "csrf_token": "",
        "schema_auth_names": "[]",
    }
    html_bytes = render_to_string(
        "drf_spectacular/swagger_ui.html",
        swagger_context,
    ).encode("utf-8")

    output_files = (
        (docs_dir / "schema.yaml", yaml_bytes),
        (docs_dir / "schema.json", json_bytes),
        (docs_dir / "index.html", html_bytes),
    )
    compressor = Compressor(use_gzip=True, use_brotli=False, quiet=True)
    for file_path, content in output_files:
        file_path.write_bytes(content)
        compressor.compress(str(file_path))

    return docs_dir


if __name__ == "__main__":
    import django

    django.setup()
    build_static_api_docs()
