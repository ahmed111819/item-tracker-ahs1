"""Initialize experimental tracking rows from the existing scanner state."""

from postgres_storage import _connect, assert_storage_ready


ORIGINAL_IDS = ("bot1", "bot2", "bot3")
TEST_IDS = tuple(f"fast-test-{bot_id}" for bot_id in ORIGINAL_IDS)


def seed_missing_state(connection):
    inserted = connection.execute(
        """
        INSERT INTO public.bot_state (bot_id, payload_gzip, updated_at)
        SELECT 'fast-test-' || original.bot_id, original.payload_gzip, now()
        FROM public.bot_state AS original
        WHERE original.bot_id = ANY(%s)
          AND NOT EXISTS (
              SELECT 1 FROM public.bot_state AS experiment
              WHERE experiment.bot_id = 'fast-test-' || original.bot_id
          )
        ON CONFLICT (bot_id) DO NOTHING
        RETURNING bot_id
        """,
        (list(ORIGINAL_IDS),),
    ).fetchall()
    return [row["bot_id"] for row in inserted]


def main():
    # PostgreSQL can copy missing compressed rows without transferring history
    # blobs to the runner. Existing experimental rows remain the restart source.
    with _connect() as connection:
        inserted = seed_missing_state(connection)
    for test_id in TEST_IDS:
        assert_storage_ready(test_id)
    print(f"Experimental tracking state ready; initialized {len(inserted)} missing row(s).")


if __name__ == "__main__":
    main()
