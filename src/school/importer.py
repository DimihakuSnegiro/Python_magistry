from .errors import SubmissionError
from .models import ImportReport
from .service import SubmissionService
from .sources import SubmissionSource


def import_source(source: SubmissionSource, service: SubmissionService) -> ImportReport:
    report = ImportReport()

    with source.open() as records:
        for record in records:
            if record.parse_error is not None:
                report.errors.append(
                    {
                        "line_number": record.line_number,
                        **record.parse_error.to_dict(),
                    }
                )
                continue

            try:
                result = service.accept(record.raw_data)
            except SubmissionError as exc:
                report.errors.append(
                    {
                        "line_number": record.line_number,
                        **exc.to_dict(),
                    }
                )
            else:
                if result.status == "accepted":
                    report.accepted.append(result.submission_id)
                else:
                    report.duplicate.append(result.submission_id)

    return report
