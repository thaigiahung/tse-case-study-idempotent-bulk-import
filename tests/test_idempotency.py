"""Idempotency: resends, conflicts, duplicates in a batch, the IntegrityError race branch."""
import pytest

from importer.models import Client, Patient

pytestmark = pytest.mark.django_db


@pytest.fixture
def seeded_owner(post_clients, make_client):
    """An owner client C-1 that patients can point to."""
    post_clients([make_client("C-1")])


@pytest.mark.parametrize("kind", ["clients", "patients"])
def test_identical_resend_is_existed_with_same_ids(
        kind, seeded_owner, post_clients, post_patients, make_client, make_patient):
    """T8: resending an identical batch -> all 200 existed, same ids, no new rows, no update."""
    if kind == "clients":
        post, model = post_clients, Client
        records = [make_client(f"C-{i}") for i in range(10, 13)]
    else:
        post, model = post_patients, Patient
        records = [make_patient(f"P-{i}") for i in range(1, 4)]
    first = post(records).json()["results"]
    assert all(r["status"] == "created" for r in first)
    stamps = {o.id: o.updated_at for o in model.objects.all()}
    count = model.objects.count()

    response = post(records)

    assert response.status_code == 207
    second = response.json()["results"]
    assert all(r["status"] == "existed" and r["status_code"] == 200 for r in second)
    assert [r["id"] for r in second] == [r["id"] for r in first]
    assert response.json()["summary"] == {"total": 3, "created": 0, "existed": 3, "failed": 0}
    assert model.objects.count() == count
    assert {o.id: o.updated_at for o in model.objects.all()} == stamps


def test_empty_vs_omitted_email_is_not_a_conflict(post_clients, make_client):
    """T8 / A7: "" and omitted email normalise to the same value, so a resend is existed."""
    post_clients([make_client("C-1", email="")])
    omitted = make_client("C-1")
    del omitted["email"]
    result = post_clients([omitted]).json()["results"][0]
    assert result["status"] == "existed"


def test_same_key_twice_in_batch_identical_is_existed(post_clients, make_client):
    """T10: duplicate key with identical data in one batch -> second is 200 existed."""
    record = make_client("C-1")
    results = post_clients([record, dict(record)]).json()["results"]
    assert [r["status_code"] for r in results] == [201, 200]
    assert results[0]["id"] == results[1]["id"]
    assert Client.objects.count() == 1


def test_same_key_twice_in_batch_different_is_conflict(post_clients, make_client):
    """T10: duplicate key with different data in one batch -> second is 409 conflict."""
    results = post_clients([make_client("C-1"), make_client("C-1", last_name="Other")]).json()["results"]
    assert [r["status_code"] for r in results] == [201, 409]
    assert results[1]["error"]["code"] == "conflict"
    assert results[1]["id"] == results[0]["id"]
    assert Client.objects.count() == 1
    assert Client.objects.get().last_name == "Virtanen"


def test_changed_data_is_a_conflict_and_never_overwrites(post_clients, make_client):
    """T14 (D1): resend with changed last_name -> 409, existing id, fields, DB unchanged."""
    first = post_clients([make_client("C-1")]).json()["results"][0]

    response = post_clients([make_client("C-1", last_name="Changed")])

    assert response.status_code == 207
    result = response.json()["results"][0]
    assert result["status"] == "failed"
    assert result["status_code"] == 409
    assert result["id"] == first["id"]
    assert result["error"]["code"] == "conflict"
    assert result["error"]["fields"] == ["last_name"]
    assert response.json()["summary"]["failed"] == 1
    assert Client.objects.get(id=first["id"]).last_name == "Virtanen"
    assert Client.objects.count() == 1


def test_conflict_lists_all_differing_fields_sorted(post_clients, make_client):
    """T14: multiple changed fields are reported as a sorted list."""
    post_clients([make_client("C-1")])
    result = post_clients([make_client("C-1", last_name="X", first_name="Y")]).json()["results"][0]
    assert result["error"]["fields"] == ["first_name", "last_name"]


def test_patient_with_different_owner_is_a_conflict(
        seeded_owner, post_clients, post_patients, make_client, make_patient):
    """T15: patient resent with a different (existing) owner -> 409 owner_source_id, unchanged."""
    post_clients([make_client("C-2")])
    first = post_patients([make_patient("P-1", owner_source_id="C-1")]).json()["results"][0]

    result = post_patients([make_patient("P-1", owner_source_id="C-2")]).json()["results"][0]

    assert result["status_code"] == 409
    assert result["id"] == first["id"]
    assert result["error"]["code"] == "conflict"
    assert result["error"]["fields"] == ["owner_source_id"]
    assert Patient.objects.get(id=first["id"]).owner.source_id == "C-1"


def test_race_branch_integrity_error_resolves_to_existed(post_clients, make_client, monkeypatch):
    """T13: pre-select misses an existing row -> IntegrityError -> 200 existed; next record still created."""
    first = post_clients([make_client("C-1")]).json()["results"][0]
    monkeypatch.setattr("importer.services.find_existing", lambda *a, **k: None)

    response = post_clients([make_client("C-1"), make_client("C-2")])

    assert response.status_code == 207
    results = response.json()["results"]
    assert results[0]["status"] == "existed"
    assert results[0]["status_code"] == 200
    assert results[0]["id"] == first["id"]
    assert results[1]["status"] == "created"
    assert results[1]["status_code"] == 201
    assert Client.objects.count() == 2
