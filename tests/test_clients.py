"""Client import: happy path, validation, envelope errors, clinic scoping."""
import pytest
from django.db import OperationalError

from importer.models import Client
from importer.services import MAX_BATCH_SIZE

pytestmark = pytest.mark.django_db


def test_database_busy_returns_503_json(api, monkeypatch, make_client):
    """Whole-batch DB failure (e.g. lock timeout): 503 + Retry-After, nothing saved."""
    def locked(records):
        raise OperationalError("database is locked")

    monkeypatch.setattr("importer.services.import_clients", locked)
    response = api.post("/api/clients/bulk", {"records": [make_client("C-1")]}, format="json")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_busy"
    assert response["Retry-After"] == "5"
    assert Client.objects.count() == 0


def test_new_clients_are_created_in_request_order(post_clients, make_client):
    """T1: a batch of new clients -> 207, each 201 created, ids in request order."""
    records = [make_client(f"C-{i}", first_name=f"N{i}") for i in range(3)]
    response = post_clients(records)

    assert response.status_code == 207
    body = response.json()
    assert body["summary"] == {"total": 3, "created": 3, "existed": 0, "failed": 0}
    assert [r["index"] for r in body["results"]] == [0, 1, 2]
    assert [r["source_id"] for r in body["results"]] == ["C-0", "C-1", "C-2"]
    assert all(r["status"] == "created" and r["status_code"] == 201 for r in body["results"])
    for r in body["results"]:
        assert Client.objects.get(id=r["id"]).source_id == r["source_id"]
    assert Client.objects.count() == 3


def test_mixed_batch_isolates_invalid_records(post_clients, make_client):
    """T2: invalid records fail per record (400) without blocking valid ones."""
    no_clinic = make_client("C-4")
    del no_clinic["clinic_id"]
    records = [
        make_client("C-1"),
        make_client("C-2", first_name=""),
        make_client("C-3", email="not-an-email"),
        no_clinic,
        make_client("C-5"),
    ]
    response = post_clients(records)

    assert response.status_code == 207
    results = response.json()["results"]
    assert [r["status_code"] for r in results] == [201, 400, 400, 400, 201]
    for r in results[1:4]:
        assert r["status"] == "failed"
        assert r["id"] is None
        assert r["error"]["code"] == "validation_error"
        assert isinstance(r["error"]["fields"], dict)
    assert "first_name" in results[1]["error"]["fields"]
    assert "email" in results[2]["error"]["fields"]
    assert "clinic_id" in results[3]["error"]["fields"]
    assert response.json()["summary"] == {"total": 5, "created": 2, "existed": 0, "failed": 3}
    assert Client.objects.count() == 2


@pytest.mark.parametrize("body", [
    {},
    {"records": None},
    {"records": "nope"},
    {"records": {"a": 1}},
    {"records": []},
])
def test_bad_envelope_is_400_and_writes_nothing(api, body):
    """T3: records missing / not a list / empty -> 400, nothing written."""
    response = api.post("/api/clients/bulk", body, format="json")
    assert response.status_code == 400
    assert Client.objects.count() == 0


def test_oversized_batch_is_413_and_writes_nothing(post_clients, make_client):
    """T3: more than MAX_BATCH_SIZE records -> 413, nothing written."""
    records = [make_client(f"C-{i}") for i in range(MAX_BATCH_SIZE + 1)]
    response = post_clients(records)
    assert response.status_code == 413
    assert Client.objects.count() == 0


def test_same_source_id_in_two_clinics_makes_two_rows(post_clients, make_client):
    """T7 (A1, D2): source_id is unique per clinic; one batch may mix clinics."""
    response = post_clients([
        make_client("C-1001", clinic_id="kettu-espoo"),
        make_client("C-1001", clinic_id="kettu-turku"),
    ])
    results = response.json()["results"]
    assert response.status_code == 207
    assert [r["status_code"] for r in results] == [201, 201]
    assert results[0]["id"] != results[1]["id"]
    assert Client.objects.filter(source_id="C-1001").count() == 2


def test_empty_email_is_normalised_to_null(post_clients, make_client):
    """A7: "" email is stored as NULL and strings are trimmed."""
    response = post_clients([make_client("C-1", email="", first_name="  Aino  ")])
    client = Client.objects.get(id=response.json()["results"][0]["id"])
    assert client.email is None
    assert client.first_name == "Aino"


def test_malformed_json_is_400(api):
    """T3: an unparseable body is an envelope error -> 400, nothing written."""
    response = api.post("/api/clients/bulk", "{not json", content_type="application/json")
    assert response.status_code == 400
    assert Client.objects.count() == 0


def test_non_object_record_fails_only_that_record(post_clients, make_client):
    """T2: a record that is not an object -> 400 validation_error; neighbours still created."""
    results = post_clients([make_client("C-1"), "oops", make_client("C-2")]).json()["results"]
    assert [r["status_code"] for r in results] == [201, 400, 201]
    assert results[1]["error"]["code"] == "validation_error"
    assert Client.objects.count() == 2


def test_batch_size_limit_is_configurable(post_clients, make_client, monkeypatch):
    """T3: the limit comes from IMPORT_MAX_BATCH_SIZE (here patched to 2): 3 records -> 413, 2 -> 207."""
    monkeypatch.setattr("importer.services.MAX_BATCH_SIZE", 2)
    assert post_clients([make_client(f"C-{i}") for i in range(3)]).status_code == 413
    assert Client.objects.count() == 0
    assert post_clients([make_client(f"C-{i}") for i in range(2)]).status_code == 207
