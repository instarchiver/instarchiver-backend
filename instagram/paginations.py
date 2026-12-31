from base64 import b64decode
from base64 import urlsafe_b64encode
from urllib import parse

from django.db import connections
from django.db import transaction
from django.db.models import QuerySet
from django.db.models.query import EmptyQuerySet
from rest_framework.exceptions import NotFound
from rest_framework.pagination import CursorPagination
from rest_framework.utils.urls import remove_query_param
from rest_framework.utils.urls import replace_query_param

ALLOWED_DRF_CURSOR_KEYS = frozenset({"o", "r", "p"})


def _decode_offset_cursor(
    request,
    query_param: str,
    prefix: str,
    max_results: int,
    invalid_message: str,
) -> int:
    encoded = request.query_params.get(query_param)
    if encoded in (None, ""):
        return 0
    if "=" in encoded:
        raise NotFound(invalid_message)

    try:
        padded = encoded + ("=" * (-len(encoded) % 4))
        raw = b64decode(
            padded.encode("ascii"),
            altchars=b"-_",
            validate=True,
        ).decode("ascii")
    except (TypeError, ValueError) as exc:
        raise NotFound(invalid_message) from exc

    if not raw.startswith(prefix):
        raise NotFound(invalid_message)
    raw_offset = raw[len(prefix) :]
    if not raw_offset or not raw_offset.isdigit() or raw_offset.startswith("0"):
        raise NotFound(invalid_message)
    offset = int(raw_offset)
    if offset >= max_results:
        raise NotFound(invalid_message)
    return offset


def _encode_offset_cursor(
    request,
    query_param: str,
    prefix: str,
    offset: int,
) -> str:
    encoded = (
        urlsafe_b64encode(f"{prefix}{offset}".encode("ascii"))
        .rstrip(b"=")
        .decode("ascii")
    )
    return replace_query_param(request.build_absolute_uri(), query_param, encoded)


class ViewCountAwareCursorPagination(CursorPagination):
    """Cursor pagination that switches to opaque offset cursors for view_count sorting.

    Avoids exposing view_count values in cursor tokens and avoids deferred
    attribute lookups when view_count is omitted from SELECT.
    """

    _using_offset_cursor = False
    view_count_cursor_prefix = "vo="
    view_count_max_results = 200
    view_count_tiebreaker = "created_at"

    def _build_view_count_ordering(self, ordering: tuple[str, ...]) -> tuple[str, ...]:
        seen: set[str] = set()
        result: list[str] = []
        for field in ordering:
            name = field.lstrip("-")
            if name not in seen:
                seen.add(name)
                result.append(field)

        direction = "-" if ordering[0].startswith("-") else ""
        if self.view_count_tiebreaker not in seen:
            result.append(f"{direction}{self.view_count_tiebreaker}")
        if "pk" not in seen:
            result.append(f"{direction}pk")
        return tuple(result)

    def decode_cursor(self, request):
        """Reject unknown cursor keys so view-count cursors cannot cross modes."""
        encoded = request.query_params.get(self.cursor_query_param)
        if encoded:
            try:
                querystring = b64decode(encoded.encode("ascii")).decode("ascii")
                tokens = parse.parse_qs(querystring, keep_blank_values=True)
            except (TypeError, ValueError) as exc:
                raise NotFound(self.invalid_cursor_message) from exc
            if set(tokens.keys()) - ALLOWED_DRF_CURSOR_KEYS:
                raise NotFound(self.invalid_cursor_message)
        return super().decode_cursor(request)

    def paginate_queryset(self, queryset, request, view=None):
        """Use capped opaque offset cursors when view_count is the primary sort."""
        ordering = self.get_ordering(request, queryset, view)
        if not ordering or ordering[0].lstrip("-") != "view_count":
            self._using_offset_cursor = False
            return super().paginate_queryset(queryset, request, view=view)

        self._using_offset_cursor = True
        self.request = request
        page_size = self.get_page_size(request)
        if not page_size:
            return None

        offset = _decode_offset_cursor(
            request,
            self.cursor_query_param,
            self.view_count_cursor_prefix,
            self.view_count_max_results,
            self.invalid_cursor_message,
        )
        deterministic_ordering = self._build_view_count_ordering(ordering)
        self.ordering = deterministic_ordering
        ordered_qs = queryset.order_by(*deterministic_ordering)

        remaining = self.view_count_max_results - offset
        can_have_next = remaining > page_size
        fetch_limit = page_size + 1 if can_have_next else remaining

        hydrate = getattr(view, "hydrate_popular_page", None)
        if callable(hydrate):
            # Clear select_related so the PK scan avoids joining unused tables.
            pks = list(
                ordered_qs.select_related(None).values_list("pk", flat=True)[
                    offset : offset + fetch_limit
                ],
            )
            has_more = can_have_next and len(pks) > page_size
            page_pks = pks[:page_size]
            page_items = hydrate(page_pks) if page_pks else []
        else:
            items = list(ordered_qs[offset : offset + fetch_limit])
            has_more = can_have_next and len(items) > page_size
            page_items = items[:page_size]

        self.page_size = page_size
        self.offset = offset
        self.has_next = has_more
        self.has_previous = offset > 0
        self.page = page_items
        if (self.has_previous or self.has_next) and self.template is not None:
            self.display_page_controls = True
        return page_items

    def get_next_link(self):
        """Return next cursor link using vo= offsets in view_count mode."""
        if not self._using_offset_cursor:
            return super().get_next_link()
        if not self.has_next or self.page_size is None:
            return None
        return _encode_offset_cursor(
            self.request,
            self.cursor_query_param,
            self.view_count_cursor_prefix,
            self.offset + self.page_size,
        )

    def get_previous_link(self):
        """Return previous cursor link using vo= offsets in view_count mode."""
        if not self._using_offset_cursor:
            return super().get_previous_link()
        if not self.has_previous or self.page_size is None:
            return None
        prev_offset = max(0, self.offset - self.page_size)
        if prev_offset == 0:
            return remove_query_param(
                self.request.build_absolute_uri(),
                self.cursor_query_param,
            )
        return _encode_offset_cursor(
            self.request,
            self.cursor_query_param,
            self.view_count_cursor_prefix,
            prev_offset,
        )


class InstagramUserCursorPagination(CursorPagination):
    """
    Cursor pagination for Instagram User list.
    Orders by created_at (descending) with username as tie-breaker for stability.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-created_at"  # Most recent users first
    cursor_query_param = "cursor"


class StoryCursorPagination(ViewCountAwareCursorPagination):
    """
    Cursor pagination for Story list.
    Orders by created_at (descending) for most recent stories first.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-created_at"  # Most recent stories first
    cursor_query_param = "cursor"
    view_count_tiebreaker = "created_at"


class InstagramUserHistoryCursorPagination(CursorPagination):
    """
    Cursor pagination for Instagram User history records.
    Orders by history_date (descending) to show most recent changes first.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-history_date"  # Most recent history records first
    cursor_query_param = "cursor"


class PostCursorPagination(ViewCountAwareCursorPagination):
    """
    Cursor pagination for Post list.
    Orders by created_at (descending) for most recent posts first.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-created_at"  # Most recent posts first
    cursor_query_param = "cursor"
    view_count_tiebreaker = "post_created_at"


class PostAISearchCursorPagination(CursorPagination):
    """
    Cursor pagination for AI-powered post search.
    Orders by similarity_score (descending) for most relevant posts first.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-similarity_score"  # Most similar posts first
    cursor_query_param = "cursor"


class SimilarCursorPagination(CursorPagination):
    """Opaque offset-cursor pagination capped at top-K results for similarity views.

    Avoids COUNT(*) scans, keeps ascending distance ordering intact for HNSW
    index scans, and enables strict_order iterative scanning on PostgreSQL.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    max_results = 200
    cursor_query_param = "cursor"
    template = None

    def to_html(self) -> str:
        """Disable browsable API pagination controls."""
        return ""

    def _fetch_postgres_slice(self, queryset, offset, fetch_limit):
        conn = connections[queryset.db]
        was_in_tx = conn.in_atomic_block or not conn.get_autocommit()
        prev_iterative = None
        if was_in_tx:
            with conn.cursor() as cursor:
                cursor.execute("SELECT current_setting('hnsw.iterative_scan', true)")
                row = cursor.fetchone()
                prev_iterative = row[0] if row else None

        with transaction.atomic(using=queryset.db):
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('hnsw.iterative_scan', 'strict_order', true)",
                )
            items = list(queryset[offset : offset + fetch_limit])

        # Savepoint rollback already reverts set_config(..., true); only restore
        # on normal exit so an outer transaction does not keep strict_order.
        if was_in_tx:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('hnsw.iterative_scan', %s, true)",
                    [prev_iterative or None],
                )
        return items

    def _decode_offset(self, request) -> int:
        return _decode_offset_cursor(
            request,
            self.cursor_query_param,
            "o=",
            self.max_results,
            self.invalid_cursor_message,
        )

    def _encode_offset(self, offset: int) -> str:
        return _encode_offset_cursor(
            self.request,
            self.cursor_query_param,
            "o=",
            offset,
        )

    def paginate_queryset(self, queryset, request, view=None):
        """Slice up to max_results items without running a COUNT(*) query."""
        self.request = request
        page_size = self.get_page_size(request)
        if not page_size:
            return None

        offset = self._decode_offset(request)

        if isinstance(queryset, EmptyQuerySet):
            if offset > 0:
                raise NotFound(self.invalid_cursor_message)
            self.page_size = page_size
            self.offset = 0
            self.has_next = False
            self.has_previous = False
            return []

        remaining = self.max_results - offset
        can_have_next = remaining > page_size
        fetch_limit = page_size + 1 if can_have_next else remaining

        if (
            isinstance(queryset, QuerySet)
            and connections[queryset.db].vendor == "postgresql"
        ):
            items = self._fetch_postgres_slice(queryset, offset, fetch_limit)
        else:
            items = list(queryset[offset : offset + fetch_limit])

        if offset > 0 and not items:
            raise NotFound(self.invalid_cursor_message)

        self.page_size = page_size
        self.offset = offset
        self.has_next = can_have_next and len(items) > page_size
        self.has_previous = offset > 0
        return items[:page_size]

    def get_next_link(self):
        """Return URL for the next cursor page, or None if no results remain."""
        if not self.has_next:
            return None
        return self._encode_offset(self.offset + self.page_size)

    def get_previous_link(self):
        """Return URL for the previous cursor page, or None on the first page."""
        if not self.has_previous:
            return None
        prev_offset = max(0, self.offset - self.page_size)
        if prev_offset == 0:
            return remove_query_param(
                self.request.build_absolute_uri(),
                self.cursor_query_param,
            )
        return self._encode_offset(prev_offset)
