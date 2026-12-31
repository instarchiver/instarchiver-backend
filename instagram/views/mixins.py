import hashlib
import json

from django.core.cache import cache
from rest_framework import status
from rest_framework.response import Response


def build_cache_key(prefix: str, request) -> str:
    """Build a cache key scoped by scheme, host, path, and sorted query params.

    Args:
        prefix: Short key prefix naming the endpoint.
        request: Incoming DRF request.

    Returns:
        Cache key string safe against host-header and path collisions.
    """
    params = sorted(dict(request.query_params).items())
    key_source = json.dumps([request.build_absolute_uri(request.path), params])
    md5_hash = hashlib.md5(key_source.encode(), usedforsecurity=False).hexdigest()
    return f"{prefix}_{md5_hash}"


def build_canonical_cache_key(
    prefix: str,
    request,
    allowed_params: tuple[str, ...],
) -> str:
    """Build a cache key using only recognized query params.

    Ignores unknown parameters so arbitrary keys cannot bypass the cache.

    Args:
        prefix: Short key prefix naming the endpoint.
        request: Incoming DRF request.
        allowed_params: Query parameter names included in the key.

    Returns:
        Cache key string scoped by scheme, host, path, and allowed params.
    """
    params = sorted(
        (key, request.query_params.getlist(key))
        for key in allowed_params
        if key in request.query_params
    )
    key_source = json.dumps([request.build_absolute_uri(request.path), params])
    md5_hash = hashlib.md5(key_source.encode(), usedforsecurity=False).hexdigest()
    return f"{prefix}_{md5_hash}"


class CachedListMixin:
    """Cache 200 list responses per scheme, host, and query params.

    Pagination links are built from the request host, so the host is part of
    the key. Otherwise a request with a forged Host or X-Forwarded-Host header
    could store links to another domain for every visitor. Views with path
    parameters should override get_cache_key to call build_cache_key.
    """

    cache_prefix: str
    cache_ttl = 30

    def get_cache_key(self, request):
        params = sorted(dict(request.query_params).items())
        key_source = json.dumps([request.build_absolute_uri("/"), params])
        md5_hash = hashlib.md5(key_source.encode(), usedforsecurity=False).hexdigest()
        return f"{self.cache_prefix}_{md5_hash}"

    def get_cache_ttl(self, request) -> int:
        """Return the cache TTL in seconds for this response."""
        return self.cache_ttl

    def list(self, request, *args, **kwargs):
        cache_key = self.get_cache_key(request)
        cached_response = cache.get(cache_key)
        if cached_response is not None:
            return Response(cached_response)

        response = super().list(request, *args, **kwargs)
        if response.status_code == status.HTTP_200_OK:
            cache.set(cache_key, response.data, self.get_cache_ttl(request))
        return response
