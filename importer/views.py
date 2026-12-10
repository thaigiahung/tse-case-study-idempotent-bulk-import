import logging

from django.db import OperationalError
from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services

logger = logging.getLogger(__name__)


def _bulk_import(request, import_fn):
    # Envelope checks: reject the whole request, nothing is processed.
    try:
        body = request.data
    except ParseError:
        body = None  # malformed JSON: same 400 as any other bad envelope
    records = body.get("records") if isinstance(body, dict) else None
    if not isinstance(records, list) or not records:
        return Response(
            {"error": {"code": "invalid_request",
                       "message": 'Body must be {"records": [...]} with at least one record.'}},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if len(records) > services.MAX_BATCH_SIZE:
        return Response(
            {"error": {"code": "batch_too_large",
                       "message": f"At most {services.MAX_BATCH_SIZE} records per request."}},
            status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        )

    try:
        results = import_fn(records)
    except OperationalError:
        # Only OperationalError (e.g. SQLite "database is locked" after the
        # timeout), not DatabaseError: that would also hide real bugs such as
        # IntegrityError as "busy". The batch transaction rolled back, so
        # nothing was saved and the caller can safely resend (spec section 5).
        logger.exception("Bulk import failed at the database level")
        response = Response(
            {"error": {"code": "database_busy",
                       "message": "Nothing was saved. Safe to resend the whole batch."}},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
        response["Retry-After"] = "5"
        return response
    count = lambda s: sum(1 for r in results if r["status"] == s)  # noqa: E731
    summary = {
        "total": len(results),
        "created": count("created"),
        "existed": count("existed"),
        "failed": count("failed"),
    }
    # 207 Multi-Status: the batch was processed, each record has its own status_code.
    return Response({"results": results, "summary": summary}, status=status.HTTP_207_MULTI_STATUS)


class ClientBulkView(APIView):
    def post(self, request):
        return _bulk_import(request, services.import_clients)


class PatientBulkView(APIView):
    def post(self, request):
        return _bulk_import(request, services.import_patients)
