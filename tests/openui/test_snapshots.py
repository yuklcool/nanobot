"""Storage contracts needed before attaching OpenUI to a running gateway."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from nanobot.openui.snapshots import UiConflictError, UiScope, UiSnapshot, UiSnapshotStore


@pytest.fixture
def scope():
    return UiScope(owner="local-host", session_key="websocket:task", generation="generation-1")


@pytest.fixture
def store(tmp_path, scope):
    store = UiSnapshotStore(tmp_path / "ui.sqlite3")
    store.create(scope, UiSnapshot(
        chat_id="task", session_generation=scope.generation, turn_id="turn-1",
        block_id="block-1", library_hash="nanobot-openui-poc-v1",
    ), state_keys=frozenset({"$period"}))
    return store


def finish(store, scope):
    return store.advance(scope, "block-1", revision=1, expected_seq=0,
                         delta='root = Panel([Text("Task 08")])', status="complete")


def test_restart_restores_source_and_independent_state_version(store, scope):
    finished = finish(store, scope)
    saved = store.save_state(scope, "block-1", revision=1, expected_state_version=0,
                             state={"$period": "30"})
    restored = UiSnapshotStore(store.path).read(scope, "block-1")
    assert restored == saved
    assert restored.source == finished.source
    assert restored.seq == finished.seq
    assert restored.state == {"$period": "30"}
    assert restored.state_version == 1
    with pytest.raises(UiConflictError):
        store.save_state(scope, "block-1", revision=1, expected_state_version=0,
                         state={"$period": "7"})
    with pytest.raises(UiConflictError):
        store.advance(scope, "block-1", revision=1, expected_seq=finished.seq, delta="late")


@pytest.mark.parametrize("field", ["owner", "session_key", "generation"])
def test_snapshot_isolated_by_trusted_scope(store, scope, field):
    other = UiScope.model_validate({**scope.model_dump(), field: "other"})
    with pytest.raises(KeyError):
        store.read(other, "block-1")


def test_concurrent_writers_cannot_silently_overwrite(store, scope):
    finish(store, scope)

    def save(value):
        try:
            return store.save_state(scope, "block-1", revision=1, expected_state_version=0,
                                    state={"$period": value}).state
        except UiConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ["7", "30"]))
    winners = [value for value in results if value is not None]
    assert len(winners) == 1
    assert store.read(scope, "block-1").state == winners[0]


def test_delete_survives_restart_and_rejects_delayed_generation(store, scope):
    original = store.read(scope, "block-1")
    store.delete_generation(scope)
    restarted = UiSnapshotStore(store.path)
    with pytest.raises(KeyError):
        restarted.read(scope, "block-1")
    with pytest.raises(UiConflictError):
        restarted.create(scope, original)
    new_scope = UiScope.model_validate({**scope.model_dump(), "generation": "generation-2"})
    restarted.create(new_scope, UiSnapshot.model_validate({
        **original.model_dump(), "session_generation": new_scope.generation,
    }))
    assert restarted.read(new_scope, "block-1").session_generation == "generation-2"


def test_limits_and_state_allowlist_leave_previous_snapshot_intact(store, scope):
    before = store.read(scope, "block-1")
    with pytest.raises(ValidationError):
        store.advance(scope, "block-1", revision=1, expected_seq=0, delta="界" * 50_000)
    assert store.read(scope, "block-1") == before
    finish(store, scope)
    for state in ({"secret": "token"}, {"$period": "x" * 17_000}, {"$period": float("nan")}):
        with pytest.raises(ValueError):
            store.save_state(scope, "block-1", revision=1, expected_state_version=0, state=state)
    assert store.read(scope, "block-1").state_version == 0


def test_future_schema_is_not_silently_rewritten(store, scope):
    import sqlite3

    with sqlite3.connect(store.path) as db:
        db.execute("PRAGMA user_version = 999")
    with pytest.raises(UiConflictError, match="unsupported"):
        UiSnapshotStore(store.path)


def test_restart_settles_only_interrupted_streams_once(store, scope):
    original = store.read(scope, "block-1")
    store.create(scope, original.model_copy(update={"block_id": "finished"}))
    complete = store.advance(scope, "finished", revision=1, expected_seq=0, status="complete", delta='root = Panel([])')
    restarted = UiSnapshotStore(store.path)
    restarted.interrupt_streams()
    interrupted = restarted.read(scope, "block-1")
    assert interrupted.status == "failed" and interrupted.error_code == "UI_STREAM_INTERRUPTED"
    assert interrupted.seq == original.seq + 1
    assert restarted.read(scope, "finished") == complete
    restarted.interrupt_streams()
    assert restarted.read(scope, "block-1") == interrupted


def test_deployed_alarm_snapshot_upgrades_its_layout_and_partial_projection():
    from nanobot.webui.openui_runtime import LIBRARY_HASH

    restored = UiSnapshot.model_validate({
        "chat_id": "chat", "session_generation": "generation", "turn_id": "original", "block_id": "saved",
        "library_hash": "df25b055fcb2bfa96e83154123dc6c04a2d9261553126dbc135549b0f278637c",
        "tables": {"alarms": {"data_ref": "alarms", "title": "报警", "columns": {"type": "报警类型"},
                              "rows": [{"id": "group", "values": {"type": "回路欠电流"}}],
                              "source_tool": "sql", "source_call_id": "call", "captured_at": 1.0}},
    })
    assert restored.library_hash == LIBRARY_HASH
    assert restored.tables["alarms"].rows[0].alarm_action == "details"


def test_deployed_previous_and_earlier_library_hashes_upgrade_to_current():
    from nanobot.webui.openui_runtime import LIBRARY_HASH

    for legacy_hash in (
        "91599721a5e5eb2e058e15424db9cc28182b04ebe94137fa391293d32c58459d",
        "fd244e5ffb3c47f121cff843c8127f003b3b9ab5a0b351de969365ba62ed2ed3",
        "df25b055fcb2bfa96e83154123dc6c04a2d9261553126dbc135549b0f278637c",
        "d9b9864e7d1e988c3655ed54fa0d47f7cf6aa2be439343d69a79f6dccb057f70",
        "be83d5026a5e4bc4212ab1028074db5a8eae845afdc4947b538c5155918defab",
    ):
        restored = UiSnapshot.model_validate({
            "chat_id": "chat", "session_generation": "generation",
            "turn_id": "original", "block_id": "saved", "library_hash": legacy_hash,
        })
        assert restored.library_hash == LIBRARY_HASH

    unknown = UiSnapshot.model_validate({
        "chat_id": "chat", "session_generation": "generation",
        "turn_id": "original", "block_id": "saved", "library_hash": "unknown-legacy-hash",
    })
    assert unknown.library_hash == "unknown-legacy-hash"
