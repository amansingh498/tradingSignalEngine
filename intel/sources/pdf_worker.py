"""
Isolated PDF Extraction Subprocess Worker.
Executed via `python -m intel.sources.pdf_worker <pdf_path> <max_pages>`
so malformed or oversized PDFs cannot crash or OOM the API/scheduler process.
"""
from __future__ import annotations

import sys


def main() -> int:
    if len(sys.argv) < 2:
        return 1
    pdf_path = sys.argv[1]
    max_pages = int(sys.argv[2]) if len(sys.argv) > 2 else 12
    try:
        import pdfplumber

        chunks = []
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages[:max_pages]:
                txt = page.extract_text() or ""
                if txt:
                    chunks.append(txt)
        sys.stdout.write("\n".join(chunks).strip())
        return 0
    except Exception as exc:
        sys.stderr.write(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
