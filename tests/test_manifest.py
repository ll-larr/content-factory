from pathlib import Path

import pytest
from factory import manifest as storage
from factory.manifest import Manifest, ManifestError


def test_add_is_idempotent(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    m.add("ep01/storyboard/001", kind="frame")
    m.set_status("ep01/storyboard/001", "generating")
    m.add("ep01/storyboard/001", kind="frame")  # повторное add не сбрасывает статус
    assert m.get("ep01/storyboard/001")["status"] == "generating"


def test_done_reopens_only_into_pending(tmp_path):
    """`done` — не тупик, но и не проходной двор.

    Единственный выход из принятого — обратно в очередь на перегенерацию: этого
    требует гейт устаревшего референса, который советует `review.py requeue`
    (раньше совет был невыполним, см. ALLOWED). Прямые переходы в `generated`,
    `rejected` и `accepted_with_notes` по-прежнему запрещены: заново принять или
    отклонить можно только то, что заново сгенерировано.
    """
    m = Manifest(tmp_path / "manifest.json")
    m.add("x", kind="frame")
    m.set_status("x", "generating")
    m.set_status("x", "generated", file="x.png")
    m.set_status("x", "done")
    for forbidden in ("generated", "rejected", "accepted_with_notes"):
        with pytest.raises(ManifestError, match="not allowed"):
            m.set_status("x", forbidden)
    m.set_status("x", "pending")
    assert m.get("x")["status"] == "pending"


def test_rejected_requires_reason(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    m.add("x", kind="frame")
    m.set_status("x", "generating")
    m.set_status("x", "generated")
    with pytest.raises(ManifestError, match="reject_reason"):
        m.set_status("x", "rejected")
    m.set_status("x", "rejected", reject_reason="anatomy: extra fingers")
    m.set_status("x", "pending")  # перегенерация разрешена


def test_pending_filter_and_persistence(tmp_path):
    path = tmp_path / "manifest.json"
    m = Manifest(path)
    m.add("a", kind="frame")
    m.add("b", kind="segment")
    m.set_status("a", "generating")
    m.set_status("a", "generated", file="a.png", credits_spent=2.0)
    m.set_status("a", "done")
    m.save()

    m2 = Manifest(path)  # перечитываем с диска
    assert m2.pending() == ["b"]
    assert m2.pending(kind="frame") == []
    assert m2.credits_total() == 2.0


def test_get_unknown_id_raises(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    with pytest.raises(ManifestError, match="unknown item_id"):
        m.get("nope")


def test_unknown_field_raises(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    m.add("x", kind="frame")
    m.set_status("x", "generating")
    with pytest.raises(ManifestError, match="unknown fields"):
        m.set_status("x", "generated", fiel="typo.png")


def test_crash_resume_generating_to_pending(tmp_path):
    path = tmp_path / "manifest.json"
    m = Manifest(path)
    m.add("x", kind="segment")
    m.set_status("x", "generating")
    m.save()
    # «упали», перезапустились: вернуть зависший item в очередь
    m2 = Manifest(path)
    assert m2.get("x")["status"] == "generating"
    m2.set_status("x", "pending")
    assert m2.pending() == ["x"]


def review_ready(m, item_id="x", kind="frame"):
    """Довести item до generated (готов к ревью)."""
    m.add(item_id, kind=kind)
    m.set_status(item_id, "generating")
    m.set_status(item_id, "generated", file=f"{item_id}.png")


def test_generation_ends_in_generated_then_review_accepts(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    review_ready(m)
    assert m.get("x")["status"] == "generated"
    m.set_status("x", "done")  # ревью: принято
    assert m.get("x")["status"] == "done"
    # Что можно и чего нельзя после `done` — в test_done_reopens_only_into_pending.


def test_generating_to_done_directly_is_forbidden(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    m.add("x", kind="frame")
    m.set_status("x", "generating")
    with pytest.raises(ManifestError, match="not allowed"):
        m.set_status("x", "done")


def test_generating_to_rejected_directly_is_forbidden(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    m.add("x", kind="frame")
    m.set_status("x", "generating")
    with pytest.raises(ManifestError, match="not allowed"):
        m.set_status("x", "rejected", reject_reason="r")


def test_reject_count_increments_automatically(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    review_ready(m)
    assert m.get("x")["reject_count"] == 0
    m.set_status("x", "rejected", reject_reason="anatomy")
    assert m.get("x")["reject_count"] == 1
    m.set_status("x", "pending")
    m.set_status("x", "generating")
    m.set_status("x", "generated")
    m.set_status("x", "rejected", reject_reason="style")
    assert m.get("x")["reject_count"] == 2


def test_accepted_with_notes_allows_requeue(tmp_path):
    m = Manifest(tmp_path / "manifest.json")
    review_ready(m)
    m.set_status("x", "accepted_with_notes", notes="фон темноват")
    m.set_status("x", "pending")
    assert m.get("x")["status"] == "pending"


def test_reject_count_not_settable_by_caller(tmp_path):
    """reject_count — вычисляемое поле: пишет только сам set_status."""
    m = Manifest(tmp_path / "manifest.json")
    review_ready(m)
    with pytest.raises(ManifestError, match="unknown fields"):
        m.set_status("x", "rejected", reject_reason="r", reject_count=99)


def windows_permission_error(code):
    error = PermissionError("Не удалось заменить файл")
    error.winerror = code
    return error


def test_transient_windows_errors_retry_atomic_manifest_and_media_renames(tmp_path, monkeypatch):
    m = Manifest(tmp_path / "manifest.json")
    m.save()
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"before")
    failures = {"frame.png": 5, "manifest.json": 32, ".manifest.json.transaction": 33, "closed": 32}
    interrupted = {}
    replace = storage.os.replace

    def temporarily_blocked(source, destination):
        if code := failures.pop(Path(destination).name, None):
            interrupted[destination] = source
            raise windows_permission_error(code)
        if destination in interrupted:
            assert source == interrupted.pop(destination)
        replace(source, destination)

    monkeypatch.setattr(storage.os, "replace", temporarily_blocked)
    with m.edit() as live:
        live.add("frame", kind="frame")
        live.stage_file(frame, b"after")

    assert not failures and not interrupted
    assert frame.read_bytes() == b"after"
    assert Manifest(m.path).get("frame")["status"] == "pending"
    assert not list(tmp_path.glob(".*.transaction"))


def test_permanent_windows_error_has_bounded_retries_and_rolls_back_files(tmp_path, monkeypatch):
    m = Manifest(tmp_path / "manifest.json")
    m.save()
    old_manifest = m.path.read_bytes()
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"before")
    replace = storage.os.replace
    attempted = []

    def blocked_manifest(source, destination):
        if destination == m.path:
            assert frame.read_bytes() == b"after"
            attempted.append(source)
            raise windows_permission_error(5)
        replace(source, destination)

    monkeypatch.setattr(storage.os, "replace", blocked_manifest)
    monkeypatch.setattr(storage, "_REPLACE_RETRY_DELAYS", (0, 0))

    with pytest.raises(PermissionError) as problem, m.edit() as live:
        live.add("frame", kind="frame")
        live.stage_file(frame, b"after")

    assert problem.value.winerror == 5
    assert len(attempted) == 3 and len(set(attempted)) == 1
    assert not attempted[0].exists()
    assert m.path.read_bytes() == old_manifest
    assert frame.read_bytes() == b"before"
    assert not list(tmp_path.glob(".*.transaction"))


@pytest.mark.parametrize(
    "error", [PermissionError("Обычный отказ"), windows_permission_error(19), OSError("Проблема записи")],
)
def test_other_replace_errors_are_raised_without_retry(tmp_path, monkeypatch, error):
    m = Manifest(tmp_path / "manifest.json")
    m.add("frame", kind="frame")
    attempted = []

    def fail(source, _destination):
        attempted.append(source)
        raise error

    monkeypatch.setattr(storage.os, "replace", fail)
    with pytest.raises(type(error)) as problem:
        m.save()

    assert problem.value is error
    assert len(attempted) == 1
    assert not attempted[0].exists()
    assert not m.path.exists()
