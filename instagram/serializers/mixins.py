class PrivateContentMixin:
    """Blank media fields of items that belong to a private account.

    The viewer is read from the serializer context. A viewer sees the media
    when the account is public, when they are staff, or when they added the
    account. Rows without an owner stay locked for everyone except staff.
    The blur data, size and dates are always kept. Subclasses list the fields
    to blank in locked_fields, and the nested list in locked_nested with the
    item fields locked_nested_fields.
    """

    locked_fields: tuple = ("thumbnail", "media", "thumbnail_url", "media_url")
    locked_nested: str | None = None
    locked_nested_fields: tuple = (
        "thumbnail",
        "media",
        "thumbnail_url",
        "media_url",
    )

    def get_is_locked(self, obj):
        """Return True when the viewer may not see the media of obj."""
        request = self.context.get("request")
        viewer = getattr(request, "user", None)
        return not obj.user.can_view_private_content(viewer)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        locked = self.get_is_locked(instance)
        data["is_locked"] = locked
        if locked:
            for field in self.locked_fields:
                if field in data:
                    data[field] = None
            if self.locked_nested:
                for item in data.get(self.locked_nested) or []:
                    for field in self.locked_nested_fields:
                        if field in item:
                            item[field] = None
        return data
