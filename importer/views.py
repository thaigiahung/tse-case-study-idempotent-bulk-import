from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services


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

    results = import_fn(records)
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
