from apps.ingestion.models import ExtractedRecord


def resolve_evidence_reference(engagement, reference):
    """Resolve an auditor citation to a real extracted row in this engagement.

    Canonical reference format: ``<document_id>:<extracted_record_id>``.
    Filenames and free-form notes are not accepted as evidence references.
    """
    parts = str(reference or '').strip().split(':')
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    document_id, record_id = map(int, parts)
    return ExtractedRecord.objects.filter(
        id=record_id,
        document_id=document_id,
        document__engagement=engagement,
    ).first()
