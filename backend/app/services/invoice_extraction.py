import logging
import re
from io import BytesIO

from pypdf import PdfReader, apply_configuration
from pypdf.errors import PyPdfError

from backend.app.schemas.invoices import ExtractionResult, InvoiceInput


MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_PAGES = 20
MAX_CONTENT_BYTES = 1024 * 1024
LOGGER = logging.getLogger(__name__)
LABELS = {
    "Invoice Number": "invoice_number", "Supplier": "supplier_name", "GSTIN": "gstin",
    "PO Number": "po_number", "Invoice Date": "invoice_date", "Due Date": "due_date",
    "Currency": "currency", "Subtotal": "subtotal_minor", "Tax": "tax_minor", "Total": "total_amount_minor",
    "Item": "lines",
}


def minor_units(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Unrecognized money amount")
    major, _, minor = value.partition(".")
    return int(major) * 100 + int(minor.ljust(2, "0"))


def parse_item(value: str) -> dict:
    number, description, quantity, price, tax, total = [part.strip() for part in value.split("|")]
    return {"po_line_number": int(number), "description": description, "quantity": quantity,
            "unit_price_minor": minor_units(price), "tax_minor": minor_units(tax),
            "line_total_minor": minor_units(total)}


@apply_configuration(
    array_based_stream_maximum_output_length=MAX_CONTENT_BYTES,
    brotli_maximum_output_length=MAX_CONTENT_BYTES,
    lzw_maximum_output_length=MAX_CONTENT_BYTES,
    run_length_maximum_output_length=MAX_CONTENT_BYTES,
    zlib_maximum_output_length=MAX_CONTENT_BYTES,
    stream_decoding_work_maximum_length=MAX_CONTENT_BYTES * 4,
    page_tree_maximum_entries=100,
    xform_maximum_invocations_per_extraction=50,
)
def extract_pdf(content: bytes, reference: str) -> ExtractionResult:
    # shortcut: labelled text invoices only, add a new extractor when other layouts are supported.
    fields = {"lines": [], "source_document_ref": reference}
    pages: dict[str, list[int]] = {}
    try:
        reader = PdfReader(BytesIO(content), strict=True)
        if reader.is_encrypted or not 0 < len(reader.pages) <= MAX_PAGES:
            raise ValueError("Unsupported document")
        for number, page in enumerate(reader.pages, start=1):
            stream = page.get_contents()
            if stream is None or len(stream.get_data()) > MAX_CONTENT_BYTES:
                raise ValueError("Missing or oversized page content")
            extracted = page.extract_text()
            if not extracted.strip() or len(extracted) > 50_000:
                raise ValueError("Missing or oversized page text")
            for line in extracted.splitlines():
                if not line.strip():
                    continue
                label, _, value = line.strip().partition(":")
                field = LABELS[label]
                value = value.strip()
                if field == "lines":
                    fields["lines"].append(parse_item(value))
                else:
                    if field in fields:
                        raise ValueError("Repeated field")
                    fields[field] = minor_units(value) if field.endswith("_minor") else value
                field_pages = pages.setdefault(field, [])
                if number not in field_pages:
                    field_pages.append(number)
        if fields.get("currency") != "INR":
            raise ValueError("PDF currency is outside the supported layout")
        return ExtractionResult(status="EXTRACTED", fields=InvoiceInput.model_validate(fields),
                                confidence="HIGH", field_pages=pages)
    except (PyPdfError, ValueError, LookupError, TypeError, AttributeError, ArithmeticError, RecursionError) as exc:
        LOGGER.info("Invoice PDF needs extraction review (%s)", type(exc).__name__)
        return ExtractionResult(status="REVIEW_REQUIRED", confidence="UNDETERMINED",
                                issue="Unsupported, unreadable, or ambiguous PDF fields")
