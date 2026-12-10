import logging

from django.conf import settings
from django.db import DatabaseError, IntegrityError, transaction

from .models import Client, Patient
from .serializers import ClientSerializer, PatientSerializer

logger = logging.getLogger(__name__)

MAX_BATCH_SIZE = settings.IMPORT_MAX_BATCH_SIZE  # env IMPORT_MAX_BATCH_SIZE, default 500

# Fields that are part of the key / the owner lookup, not compared as data.
_KEY_FIELDS = {"clinic_id", "source_id", "owner_source_id"}


def find_existing(model, clinic_id, source_id):
    """Pre-select used before every INSERT (tests patch this to simulate a race)."""
    return model.objects.filter(clinic_id=clinic_id, source_id=source_id).first()


def _result(index, record, status, status_code, obj_id=None, error=None):
    # Echo the raw input keys so the caller can match results even for bad records.
    src = record if isinstance(record, dict) else {}
    result = {
        "index": index,
        "clinic_id": src.get("clinic_id"),
        "source_id": src.get("source_id"),
        "status": status,
        "status_code": status_code,
        "id": obj_id,
    }
    if error:
        result["error"] = error
    return result


def _failed(index, record, code, status_code, message, obj_id=None, fields=None):
    error = {"code": code, "message": message}
    if fields is not None:
        error["fields"] = fields
    return _result(index, record, "failed", status_code, obj_id, error)


def _resolve_owner(data):
    """Owner must belong to the SAME clinic as the patient (assumption A5)."""
    return Client.objects.filter(
        clinic_id=data["clinic_id"], source_id=data["owner_source_id"]
    ).first()


def _import_batch(model, serializer_cls, records, resolve_owner=None):
    results = [None] * len(records)
    valid = []  # (index, record, validated data)

    # Phase 1: validate every record, no DB access. One serializer per record,
    # so one bad record never fails the batch.
    for i, record in enumerate(records):
        if not isinstance(record, dict):
            results[i] = _failed(
                i, record, "validation_error", 400, "Record must be a JSON object.",
                fields={"non_field_errors": ["Expected a JSON object."]},
            )
            continue
        serializer = serializer_cls(data=record)
        if serializer.is_valid():
            valid.append((i, record, serializer.validated_data))
        else:
            results[i] = _failed(
                i, record, "validation_error", 400, "Invalid record.",
                fields=serializer.errors,
            )

    # Phase 2: one transaction per request. Per-record failures are returned as
    # results, never raised, so they do not roll back the rest of the batch.
    # (transaction_mode=IMMEDIATE in settings makes concurrent requests queue.)
    with transaction.atomic():
        for i, record, data in valid:
            try:
                # Per-record savepoint: a DB error on this record must not
                # abort the outer transaction (it would on PostgreSQL).
                # Echo the trimmed (validated) keys, as that is the stored identity.
                with transaction.atomic():
                    results[i] = _import_one(model, i, data, data, resolve_owner)
            except DatabaseError:
                logger.exception("Unexpected DB error importing record %s", i)
                results[i] = _failed(
                    i, data, "internal_error", 500, "Unexpected error, safe to retry."
                )
    return results


def _import_one(model, index, record, data, resolve_owner):
    values = {k: v for k, v in data.items() if k not in _KEY_FIELDS}
    owner = None
    if resolve_owner:
        owner = resolve_owner(data)
        if owner is None:
            return _failed(
                index, record, "owner_not_found", 422,
                "No client with this owner_source_id in this clinic.",
            )
        values["owner"] = owner

    clinic_id, source_id = data["clinic_id"], data["source_id"]
    existing = find_existing(model, clinic_id, source_id)

    if existing is None:
        try:
            # Savepoint: if the INSERT violates the unique constraint, only this
            # savepoint is rolled back. Without it the outer transaction would be
            # unusable (TransactionManagementError) for the following records.
            with transaction.atomic():
                obj = model.objects.create(clinic_id=clinic_id, source_id=source_id, **values)
            return _result(index, record, "created", 201, obj.id)
        except IntegrityError:
            # Lost a race with another writer. Re-fetch directly (not via
            # find_existing) and treat as a duplicate only if the row is there.
            existing = model.objects.filter(clinic_id=clinic_id, source_id=source_id).first()
            if existing is None:
                raise  # not a duplicate: reported as internal_error by the caller

    # Same key already stored: identical validated data -> existed, else conflict.
    # Never overwrite (the record may have been edited in Provet).
    differing = [f for f, v in values.items() if getattr(existing, f) != v]
    if owner is not None:
        # "owner" compares objects; report it under the API's field name.
        differing = [f for f in differing if f != "owner"]
        if existing.owner_id != owner.id:
            differing.append("owner_source_id")
    if not differing:
        return _result(index, record, "existed", 200, existing.id)
    return _failed(
        index, record, "conflict", 409,
        "Record already exists with different data.",
        obj_id=existing.id, fields=sorted(differing),
    )


def import_clients(records):
    return _import_batch(Client, ClientSerializer, records)


def import_patients(records):
    return _import_batch(Patient, PatientSerializer, records, resolve_owner=_resolve_owner)
