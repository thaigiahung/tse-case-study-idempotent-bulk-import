"""Patient import: owner resolution within the clinic."""
import pytest

from importer.models import Client, Patient

pytestmark = pytest.mark.django_db


def test_blank_date_of_birth_is_null_and_resend_is_existed(post_clients, post_patients, make_client, make_patient):
    """Blank "" date_of_birth normalises to None; resend with the date omitted is `existed`."""
    post_clients([make_client("C-1")])
    first = post_patients([make_patient("P-1", owner_source_id="C-1", date_of_birth="")])
    assert first.json()["results"][0]["status_code"] == 201
    assert Patient.objects.get(source_id="P-1").date_of_birth is None

    record = make_patient("P-1", owner_source_id="C-1")
    record.pop("date_of_birth")
    second = post_patients([record])
    assert second.json()["results"][0]["status"] == "existed"


def test_missing_owner_fails_only_that_record(post_clients, post_patients, make_client, make_patient):
    """T4: unknown owner -> 422 owner_not_found; others 201 with the right owner FK."""
    owner_id = post_clients([make_client("C-1")]).json()["results"][0]["id"]
    response = post_patients([
        make_patient("P-1", owner_source_id="C-1"),
        make_patient("P-2", owner_source_id="C-9999"),
        make_patient("P-3", owner_source_id="C-1"),
    ])

    assert response.status_code == 207
    results = response.json()["results"]
    assert [r["status_code"] for r in results] == [201, 422, 201]
    assert results[1]["status"] == "failed"
    assert results[1]["id"] is None
    assert results[1]["error"]["code"] == "owner_not_found"
    assert Patient.objects.get(id=results[0]["id"]).owner_id == owner_id
    assert Patient.objects.get(id=results[2]["id"]).owner_id == owner_id
    assert Patient.objects.count() == 2


def test_owner_in_another_clinic_is_not_found(post_clients, post_patients, make_client, make_patient):
    """T6 (A5): an owner that only exists in a different clinic -> 422."""
    post_clients([make_client("C-1", clinic_id="kettu-turku")])
    response = post_patients([make_patient("P-1", owner_source_id="C-1", clinic_id="kettu-espoo")])
    result = response.json()["results"][0]
    assert result["status_code"] == 422
    assert result["error"]["code"] == "owner_not_found"
    assert Patient.objects.count() == 0


def test_same_source_id_in_two_clinics_makes_two_patients(post_clients, post_patients, make_client, make_patient):
    """T7 (A1, D2): patient source_id is per clinic; each links to its own clinic's owner."""
    post_clients([make_client("C-1", clinic_id="kettu-espoo"),
                  make_client("C-1", clinic_id="kettu-turku")])
    response = post_patients([
        make_patient("P-77", "C-1", clinic_id="kettu-espoo"),
        make_patient("P-77", "C-1", clinic_id="kettu-turku"),
    ])
    results = response.json()["results"]
    assert [r["status_code"] for r in results] == [201, 201]
    assert Patient.objects.count() == 2
    for r in results:
        patient = Patient.objects.get(id=r["id"])
        assert patient.owner.clinic_id == patient.clinic_id


def test_patient_validation_error_lists_fields(post_patients, make_patient):
    """T2 (patients): bad date -> 400 validation_error with a fields dict."""
    response = post_patients([make_patient("P-1", date_of_birth="not-a-date")])
    result = response.json()["results"][0]
    assert response.status_code == 207
    assert result["status_code"] == 400
    assert result["error"]["code"] == "validation_error"
    assert "date_of_birth" in result["error"]["fields"]
    assert Client.objects.count() == 0 and Patient.objects.count() == 0
