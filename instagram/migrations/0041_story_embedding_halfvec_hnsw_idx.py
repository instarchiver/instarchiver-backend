from django.contrib.postgres.indexes import OpClass
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations
from django.db.models.functions import Cast
from pgvector.django import HalfVectorField
from pgvector.django import HnswIndex


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY can't run inside a transaction. If the build
    # is interrupted, the INVALID index blocks a rerun: drop it with
    # DROP INDEX CONCURRENTLY story_emb_halfvec_hnsw_idx;
    # and run migrate again.
    atomic = False

    dependencies = [
        ("instagram", "0040_user_created_at_idx"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="story",
            index=HnswIndex(
                OpClass(
                    Cast("embedding", HalfVectorField(dimensions=1536)),
                    name="halfvec_l2_ops",
                ),
                name="story_emb_halfvec_hnsw_idx",
                m=16,
                ef_construction=64,
            ),
        ),
    ]
