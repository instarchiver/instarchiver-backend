import pytest
from django.core.exceptions import ValidationError
from django.test import TestCase

from settings.models import ArchiveSetting


class ArchiveSettingModelTest(TestCase):
    def test_default_max_post_archives_per_day_is_1000(self):
        setting = ArchiveSetting.get_solo()

        assert setting.max_post_archives_per_day == 1000  # noqa: PLR2004
        assert setting.created_at is not None
        assert setting.updated_at is not None

    def test_singleton_behavior(self):
        ArchiveSetting.objects.all().delete()

        first = ArchiveSetting.get_solo()
        second = ArchiveSetting.get_solo()

        assert first.pk == 1
        assert second.pk == first.pk
        assert ArchiveSetting.objects.count() == 1

    def test_str_and_verbose_name(self):
        setting = ArchiveSetting.get_solo()

        assert str(setting) == "Archive Settings"
        assert ArchiveSetting._meta.verbose_name == "Archive Setting"  # noqa: SLF001

    def test_history_records_changes(self):
        setting = ArchiveSetting.get_solo()
        setting.max_post_archives_per_day = 250
        setting.save()

        # The migration seeds row 1 via apps.get_model, which skips history signals.
        values = list(
            ArchiveSetting.history.order_by("history_date", "history_id").values_list(
                "max_post_archives_per_day",
                flat=True,
            ),
        )
        assert values == [250]

    def test_full_clean_rejects_negative_and_overflow_values(self):
        setting = ArchiveSetting.get_solo()

        setting.max_post_archives_per_day = 0
        setting.full_clean()

        setting.max_post_archives_per_day = -1
        with pytest.raises(ValidationError):
            setting.full_clean()

        setting.max_post_archives_per_day = 2147483648
        with pytest.raises(ValidationError):
            setting.full_clean()
