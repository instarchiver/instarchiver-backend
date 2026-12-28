from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY cannot run inside a transaction. If the build
    # is interrupted, drop the INVALID index with:
    # DROP INDEX CONCURRENTLY post_created_at_idx;
    # and run migrate again.
    atomic = False

    dependencies = [
        ("instagram", "0042_post_embedding_halfvec_hnsw_idx"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="post",
            index=models.Index(fields=["created_at"], name="post_created_at_idx"),
        ),
    ]
