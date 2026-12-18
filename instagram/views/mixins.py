import hashlib
import json

from django.core.cache import cache
from rest_framework.response import Response

from instagram.models import User as InstagramUser


def viewer_cache_segment(request):
    """Return the cache key segment for the viewer of a gated response.

    Anonymous users and users who own no private account see the same data, so
    they share "anon". Staff see everything and owners see their own private
    accounts, so each owner gets a separate key.
    """
    user = request.user
    if not user.is_authenticated:
        return "anon"
    if user.is_staff:
        return "staff"
    owns_private = InstagramUser.history.model.objects.filter(
        history_user=user,
        history_type="+",
        uuid__in=InstagramUser.objects.filter(is_private=True).values("uuid"),
    ).exists()
    if owns_private:
        return f"owner:{user.pk}"
    return "anon"


class CachedListMixin:
    """Cache list responses per scheme, host and query params.

    Pagination links are built from the request host, so the host is part of
    the key. Otherwise a request with a forged Host or X-Forwarded-Host header
    could store links to another domain for every visitor.
    """

    cache_prefix: str
    cache_ttl = 30

    def get_cache_key(self, request):
        params = sorted(dict(request.query_params).items())
        key_source = json.dumps(
            [request.build_absolute_uri("/"), params, viewer_cache_segment(request)],
        )
        md5_hash = hashlib.md5(key_source.encode(), usedforsecurity=False).hexdigest()
        return f"{self.cache_prefix}_{md5_hash}"

    def list(self, request, *args, **kwargs):
        cache_key = self.get_cache_key(request)
        cached_response = cache.get(cache_key)
        if cached_response is not None:
            return Response(cached_response)

        response = super().list(request, *args, **kwargs)
        cache.set(cache_key, response.data, self.cache_ttl)
        return response
