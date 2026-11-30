"""Developer-only PDF table extraction; requires pdfplumber, not a runtime dependency."""

import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import pdfplumber

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / 'data/reference/methodology'
PDF = DIRECTORY / 'cms_cost_report_dictionary.pdf'
SOURCE_URL = 'https://data.cms.gov/sites/default/files/2024-03/9756088d-5280-4090-80b9-449d31ef25a3/Cost%20Report%20Data%20Dictionary%20Update.pdf'
FIELDS = (
    'Rural versus Urban',
    'Fiscal Year Begin Date',
    'Fiscal Year End Date',
    'Total Bed Days Available',
    'Total Assets',
    'Total Liabilities',
    'Net Patient Revenue',
    'Net Income from Service to Patients',
    'Net Income',
    'Cost To Charge Ratio',
)


def extract():
    """Keep complete table cells, worksheet references and one-based PDF page citations."""

    # 1. Prepare the target-field allowlist and extraction bookkeeping.
    documents = []
    matched = set()
    expected = set()
    for name in FIELDS:
        expected.add(name.casefold())

    # 2. Read the local PDF and enumerate one-based pages and detected tables.
    with pdfplumber.open(PDF) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            for table in page.extract_tables():
                for row in table:

                    # 2.1 Skip short rows and select only exact target field names.
                    if len(row) < 3:
                        continue
                    field = ' '.join((row[0] or '').split())
                    if field.casefold() not in expected:
                        continue

                    # 2.2 Normalize worksheet and definition cells; reject an empty definition.
                    worksheet = ' '.join((row[1] or '').split())
                    definition = ' '.join((row[2] or '').split())
                    if not definition:
                        raise ValueError('Missing definition for ' + field)

                    # 2.3 Preserve all three cells in a cited, checksummed source record.
                    text = f'Field: {field}\nWorksheet: {worksheet}\nDefinition: {definition}'
                    documents.append(
                        {
                            'id': 'cms-dictionary-' + str(len(documents)),
                            'title': 'CMS Hospital Provider Cost Report Data Dictionary: ' + field,
                            'url': SOURCE_URL + '#page=' + str(page_number),
                            'topic': field,
                            'publisher': 'data.cms.gov',
                            'source_kind': 'official',
                            'retrieved_at': datetime.now(timezone.utc).isoformat(),
                            'publication_date': None,
                            'content': text,
                            'content_sha256': hashlib.sha256(text.encode()).hexdigest(),
                            'source_page': page_number,
                            'extraction_method': 'pdf_table_cells',
                        }
                    )

                    # 2.4 Record field coverage for the final completeness check.
                    matched.add(field.casefold())

    # 3. Require every configured field before publishing the extraction.
    for name in FIELDS:
        if name.casefold() not in matched:
            raise ValueError('Expected dictionary field missing: ' + name)

    # 4. Bind all extracted definitions to the exact source PDF checksum.
    result = {
        'source_pdf_sha256': hashlib.sha256(PDF.read_bytes()).hexdigest(),
        'documents': documents,
    }

    # 5. Write the local extraction snapshot; this step does not download the PDF.
    (DIRECTORY / 'cms_dictionary_passages.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    print('Extracted', len(documents), 'definitions with page citations.')


if __name__ == '__main__':
    extract()
