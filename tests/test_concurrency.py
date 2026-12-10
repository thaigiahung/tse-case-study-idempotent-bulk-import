"""Concurrent writers: the DB unique constraint keeps exactly one row per key."""
import threading

import pytest
from django.db import connection
from rest_framework.test import APIClient

from importer.models import Client, Patient

pytestmark = pytest.mark.django_db(transaction=True)

THREADS = 8
ITERATIONS = 5
KEYS_PER_BATCH = 4


def _client_batch(iteration, last_name="Virtanen"):
    return [{"clinic_id": "kettu-espoo", "source_id": f"C-{iteration}-{k}",
             "first_name": "Aino", "last_name": last_name} for k in range(KEYS_PER_BATCH)]


def _patient_batch(iteration):
    return [{"clinic_id": "kettu-espoo", "source_id": f"P-{iteration}-{k}", "name": "Musti",
             "species": "dog", "owner_source_id": "C-owner"} for k in range(KEYS_PER_BATCH)]


def _run_threads(url, batches):
    """POST one batch per thread, all released together; return (responses, errors)."""
    barrier = threading.Barrier(len(batches))
    responses, errors = [], []

    def worker(records):
        try:
            client = APIClient()
            barrier.wait(timeout=30)
            response = client.post(url, {"records": records}, format="json")
            responses.append((response.status_code, response.json()))
        except Exception as exc:  # captured so the test can assert on it
            errors.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(b,)) for b in batches]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return responses, errors


def _by_key(responses):
    """Group per-record results by source_id; every request must have been a 207."""
    grouped = {}
    for status, body in responses:
        assert status == 207
        for r in body["results"]:
            grouped.setdefault(r["source_id"], []).append(r)
    return grouped


def test_concurrent_identical_client_batches_create_each_client_once():
    """T11: 8 threads post the same batch -> N rows, one id per key, one 201 per key, rest 200."""
    for iteration in range(ITERATIONS):
        batch = _client_batch(iteration)
        responses, errors = _run_threads("/api/clients/bulk", [batch] * THREADS)

        assert errors == []
        assert len(responses) == THREADS
        grouped = _by_key(responses)
        assert len(grouped) == KEYS_PER_BATCH
        for results in grouped.values():
            assert len({r["id"] for r in results}) == 1
            assert sorted(r["status_code"] for r in results) == [200] * (THREADS - 1) + [201]
        assert Client.objects.filter(source_id__startswith=f"C-{iteration}-").count() == KEYS_PER_BATCH


def test_concurrent_identical_patient_batches_create_each_patient_once():
    """T12: same guarantee for patients (owner exists beforehand)."""
    Client.objects.create(clinic_id="kettu-espoo", source_id="C-owner",
                          first_name="Aino", last_name="Virtanen")
    for iteration in range(ITERATIONS):
        batch = _patient_batch(iteration)
        responses, errors = _run_threads("/api/patients/bulk", [batch] * THREADS)

        assert errors == []
        assert len(responses) == THREADS
        grouped = _by_key(responses)
        assert len(grouped) == KEYS_PER_BATCH
        for results in grouped.values():
            assert len({r["id"] for r in results}) == 1
            assert sorted(r["status_code"] for r in results) == [200] * (THREADS - 1) + [201]
        assert Patient.objects.filter(source_id__startswith=f"P-{iteration}-").count() == KEYS_PER_BATCH


def test_concurrent_different_data_for_same_key_yields_one_winner():
    """T16: same key, different data per thread -> exactly one 201, the rest 409, one row."""
    for iteration in range(ITERATIONS):
        batches = [[_client_batch(iteration, last_name=f"Name{t}")[0]] for t in range(THREADS)]
        responses, errors = _run_threads("/api/clients/bulk", batches)

        assert errors == []
        assert len(responses) == THREADS
        results = _by_key(responses)[f"C-{iteration}-0"]
        assert sorted(r["status_code"] for r in results) == [201] + [409] * (THREADS - 1)
        assert len({r["id"] for r in results}) == 1
        rows = Client.objects.filter(source_id=f"C-{iteration}-0")
        assert rows.count() == 1
        winner = next(r for r in results if r["status_code"] == 201)
        assert rows.get().id == winner["id"]
