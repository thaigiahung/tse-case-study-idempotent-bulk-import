"""Shared fixtures: API client, POST helpers and record factories."""
import pytest
from rest_framework.test import APIClient

CLINIC = "kettu-espoo"


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def post_clients(api):
    """POST {"records": records} to the clients endpoint."""
    return lambda records: api.post("/api/clients/bulk", {"records": records}, format="json")


@pytest.fixture
def post_patients(api):
    """POST {"records": records} to the patients endpoint."""
    return lambda records: api.post("/api/patients/bulk", {"records": records}, format="json")


@pytest.fixture
def make_client():
    """Factory for a valid client record; keyword args override fields."""
    def factory(source_id="C-1", clinic_id=CLINIC, **overrides):
        record = {"clinic_id": clinic_id, "source_id": source_id,
                  "first_name": "Aino", "last_name": "Virtanen", "email": "aino@example.fi"}
        record.update(overrides)
        return record
    return factory


@pytest.fixture
def make_patient():
    """Factory for a valid patient record; keyword args override fields."""
    def factory(source_id="P-1", owner_source_id="C-1", clinic_id=CLINIC, **overrides):
        record = {"clinic_id": clinic_id, "source_id": source_id, "name": "Musti",
                  "species": "dog", "date_of_birth": "2019-04-02",
                  "owner_source_id": owner_source_id}
        record.update(overrides)
        return record
    return factory
