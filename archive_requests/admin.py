from django.contrib import admin
from unfold.admin import ModelAdmin

from archive_requests.models import PostArchiveRequest


@admin.register(PostArchiveRequest)
class PostArchiveRequestAdmin(ModelAdmin):
    list_display = [
        "id",
        "user",
        "status",
        "response_status_code",
        "url",
        "post",
        "created_at",
    ]
    list_filter = ["status", "response_status_code", "created_at"]
    search_fields = ["url", "user__email", "user__username"]
    list_select_related = ["user", "post"]
    ordering = ["-created_at"]

    fieldsets = [
        (
            "General",
            {
                "fields": [
                    "user",
                    "ip_address",
                    "status",
                    "response_status_code",
                    "url",
                    "post",
                    "created",
                    "created_at",
                    "updated_at",
                ],
                "classes": ["tab"],
            },
        ),
        (
            "Error",
            {
                "fields": ["error_code", "error_message"],
                "classes": ["tab"],
            },
        ),
        (
            "Payload",
            {
                "fields": ["payload"],
                "classes": ["tab"],
            },
        ),
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
