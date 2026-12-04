"""OCR for decisions whose PDF is an image scan with no text layer.

ocr_pdf_bytes(data) -> text: the PDF goes to a temp directory, is rasterized one page at a time with
pdftoppm (300 dpi, grayscale), each page image is read by tesseract (English, default page segmentation)
and deleted at once; the whole directory, PDF included, is removed on return. Page text is joined with
blank lines and tidied with text.normalise (whitespace only). Raises RuntimeError if a tool is missing or
fails, so the caller can record fetch_error instead of a wrong status.

Text from here has text_status "ok_pdf"'s sibling "ok_ocr" and text_source "ocr". It may contain
recognition errors (wrong characters in numbers and names, dropped or split words, noise from stamps and
signatures); the spot-check error rate is in checks/ocr_spotcheck.md.
"""
import glob, os, re, shutil, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import text as textmod

DPI = 300
TIMEOUT = 180  # seconds per tool call (one page)


def _bin(name):
    p = shutil.which(name) or os.path.join("/opt/homebrew/bin", name)
    if not (p and os.path.exists(p)):
        raise RuntimeError(f"{name} not installed")
    return p


def page_count(pdf):
    r = subprocess.run([_bin("pdfinfo"), pdf], capture_output=True, timeout=TIMEOUT)
    m = re.search(rb"Pages:\s+(\d+)", r.stdout)
    if r.returncode != 0 or not m:
        raise RuntimeError(f"pdfinfo exit {r.returncode}")
    return int(m.group(1))


def ocr_pdf_file(pdf, workdir):
    """OCR every page of pdf, one image at a time (each deleted right after it is read)."""
    pdftoppm, tess = _bin("pdftoppm"), _bin("tesseract")
    pages = []
    for n in range(1, page_count(pdf) + 1):
        prefix = os.path.join(workdir, "pg")
        r = subprocess.run([pdftoppm, "-r", str(DPI), "-gray", "-png", "-f", str(n), "-l", str(n), pdf, prefix],
                           capture_output=True, timeout=TIMEOUT)
        imgs = glob.glob(prefix + "*.png")
        try:
            if r.returncode != 0 or len(imgs) != 1:
                raise RuntimeError(f"pdftoppm failed on page {n} (exit {r.returncode})")
            t = subprocess.run([tess, imgs[0], "stdout", "-l", "eng"], capture_output=True, timeout=TIMEOUT)
            if t.returncode != 0:
                raise RuntimeError(f"tesseract exit {t.returncode} on page {n}")
            pages.append(t.stdout.decode("utf-8", "replace"))
        finally:
            for i in imgs:
                os.remove(i)
    return textmod.normalise("\n\n".join(pages))


def ocr_pdf_bytes(data):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.pdf")
        with open(p, "wb") as fh:
            fh.write(data)
        try:
            return ocr_pdf_file(p, d)
        except subprocess.TimeoutExpired as e:
            raise RuntimeError(f"ocr timeout: {e.cmd[0]}")
