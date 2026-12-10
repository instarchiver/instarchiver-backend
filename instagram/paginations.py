from base64 import b64decode
from base64 import urlsafe_b64encode

from django.db import connections
from django.db import transaction
from django.db.models import QuerySet
from django.db.models.query import EmptyQuerySet
from rest_framework.exceptions import NotFound
from rest_framework.pagination import CursorPagination
from rest_framework.utils.urls import remove_query_param
from rest_framework.utils.urls import replace_query_param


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


class StoryCursorPagination(CursorPagination):
    """
    Cursor pagination for Story list.
    Orders by created_at (descending) for most recent stories first.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-created_at"  # Most recent stories first
    cursor_query_param = "cursor"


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


class PostCursorPagination(CursorPagination):
    """
    Cursor pagination for Post list.
    Orders by created_at (descending) for most recent posts first.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering = "-created_at"  # Most recent posts first
    cursor_query_param = "cursor"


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
                    [prev_iterative or "off"],
                )
        return items

    def _decode_offset(self, request) -> int:
        encoded = request.query_params.get(self.cursor_query_param)
        if encoded in (None, ""):
            return 0
        if "=" in encoded:
            raise NotFound(self.invalid_cursor_message)

        try:
            padded = encoded + ("=" * (-len(encoded) % 4))
            raw = b64decode(
                padded.encode("ascii"),
                altchars=b"-_",
                validate=True,
            ).decode("ascii")
        except (TypeError, ValueError) as exc:
            raise NotFound(self.invalid_cursor_message) from exc

        if not raw.startswith("o="):
            raise NotFound(self.invalid_cursor_message)
        raw_offset = raw[2:]
        if not raw_offset or not raw_offset.isdigit() or raw_offset.startswith("0"):
            raise NotFound(self.invalid_cursor_message)
        offset = int(raw_offset)
        if offset >= self.max_results:
            raise NotFound(self.invalid_cursor_message)
        return offset

    def _encode_offset(self, offset: int) -> str:
        encoded = (
            urlsafe_b64encode(f"o={offset}".encode("ascii"))
            .rstrip(b"=")
            .decode("ascii")
        )
        return replace_query_param(
            self.request.build_absolute_uri(),
            self.cursor_query_param,
            encoded,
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
