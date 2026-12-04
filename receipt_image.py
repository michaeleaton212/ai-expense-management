"""Decode one bounded receipt into passive pixels. Discard metadata and PDF objects."""

import io
from threading import Lock

import pypdfium2 as pdfium
from PIL import Image, ImageOps

PDF_LOCK = Lock()  # PDFium cannot run concurrently in the same process.
MAX_BYTES = 3_000_000


def normalize(raw: bytes, extension: str) -> bytes:
    if len(raw) > MAX_BYTES:
        raise ValueError("Receipt exceeds 3 MB.")
    try:
        if extension == "pdf" and raw.startswith(b"%PDF-"):
            with PDF_LOCK, pdfium.PdfDocument(raw) as doc:
                if len(doc) != 1:
                    raise ValueError("Upload a single-page receipt.")
                page = doc[0]
                w, h = page.get_size()
                if min(w, h) <= 0 or max(w, h) > 3000:
                    raise ValueError("Unsupported page size.")
                bitmap = page.render(scale=min(2, 1500 / max(w, h)))
                image = bitmap.to_pil().convert("RGB")
        else:
            with Image.open(io.BytesIO(raw)) as source:
                expected = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG"}.get(extension)
                if (
                    source.format != expected
                    or source.width * source.height > 8_000_000
                    or getattr(source, "n_frames", 1) != 1
                ):
                    raise ValueError("Unsupported receipt image.")
                image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((1500, 1500))
        output = io.BytesIO()
        image.info.clear()
        image.save(output, "PNG")
        return output.getvalue()
    except Exception as exc:
        raise ValueError(
            "Upload a readable, single-page PDF, PNG or JPEG under 3 MB."
        ) from exc
