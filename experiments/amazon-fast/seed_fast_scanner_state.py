"""Initialize experimental tracking rows from the existing scanner state."""

from postgres_storage import assert_storage_ready, load_state, save_state


def main():
    for original_id in ("bot1", "bot2", "bot3"):
        test_id = f"fast-test-{original_id}"
        if not load_state(test_id, allow_missing=True):
            assert_storage_ready(original_id)
            save_state(test_id, load_state(original_id))
            print(f"Seeded {test_id}.")
        assert_storage_ready(test_id)


if __name__ == "__main__":
    main()
