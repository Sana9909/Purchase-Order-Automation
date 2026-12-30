"""Turns each file format into numbered text blocks with a position on the source."""
import csv
import io
import re
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
from charset_normalizer import from_bytes


class Unreadable(Exception):
    """Corrupt, password-protected or over a limit. Trying again cannot help."""


@dataclass
class Block:
    n: int
    text: str
    confidence: float = 1.0
    page: int | None = None
    box: list[float] | None = None  # left, top, right, bottom as fractions of the page
    sheet: str | None = None
    cell: str | None = None
    row: int | None = None
    col: int | None = None
    line: int | None = None

    def position(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None and k not in ("text", "confidence")}


PDF, IMAGE, WORD, EXCEL, CSV_, TEXT = "pdf", "image", "word", "excel", "csv", "text"
EXT = {".pdf": PDF, ".png": IMAGE, ".jpg": IMAGE, ".jpeg": IMAGE, ".tif": IMAGE, ".tiff": IMAGE, ".bmp": IMAGE,
       ".doc": WORD, ".docx": WORD, ".xls": EXCEL, ".xlsx": EXCEL, ".xlsm": EXCEL, ".csv": CSV_, ".txt": TEXT}
MAGIC = {PDF: (b"%PDF",), WORD: (b"PK\x03\x04", b"\xd0\xcf\x11\xe0"), EXCEL: (b"PK\x03\x04", b"\xd0\xcf\x11\xe0"),
         IMAGE: (b"\x89PNG", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*", b"BM")}


def file_kind(name: str) -> str | None:
    return EXT.get(Path(name).suffix.lower())


class Reader:
    def __init__(self, layout, soffice: str = "soffice", max_pages: int = 200):
        self.layout, self.soffice, self.max_pages = layout, soffice, max_pages

    def read(self, name: str, data: bytes) -> tuple[list[Block], bytes | None]:
        """Returns the blocks, and a PDF to show when the original cannot be shown directly."""
        kind = file_kind(name)
        if kind is None:
            raise Unreadable("unsupported file type")
        # The start of a PDF may be preceded by junk; every other type must begin with its signature.
        if kind in MAGIC and not (data.startswith(MAGIC[kind]) or (kind == PDF and b"%PDF" in data[:1024])):
            raise Unreadable("content does not match the file type")
        if kind == PDF:
            self._check_pdf(data)
            return self.layout.read(data, "application/pdf"), None
        if kind == IMAGE:
            return self.layout.read(data, "application/octet-stream"), None
        if kind == WORD:
            pdf = self._convert(name, data, "pdf")
            self._check_pdf(pdf)
            return self.layout.read(pdf, "application/pdf"), pdf
        if kind == EXCEL:
            if not data.startswith(b"PK"):
                data = self._convert(name, data, "xlsx")
            return self._excel(data), None
        if kind == CSV_:
            return self._csv(data), None
        return text_blocks(decode(data)), None

    def _check_pdf(self, data: bytes):
        import pdfplumber
        from pdfplumber.utils.exceptions import PdfminerException
        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                pages = len(pdf.pages)
        except PdfminerException as e:
            locked = "Password" in repr(e) or "Encrypt" in repr(e)
            raise Unreadable("password-protected" if locked else "corrupt PDF") from e
        except Exception as e:
            raise Unreadable("corrupt PDF") from e
        if not 0 < pages <= self.max_pages:
            raise Unreadable("too many pages" if pages else "no pages")

    def _convert(self, name: str, data: bytes, to: str) -> bytes:
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / f"in{Path(name).suffix.lower()}"  # never use the sender's file name on disk
            src.write_bytes(data)
            try:
                subprocess.run([self.soffice, f"-env:UserInstallation={(Path(d) / 'profile').as_uri()}", "--headless",
                                "--norestore", "--convert-to", to, "--outdir", d, str(src)],
                               check=True, timeout=120, capture_output=True)
            except FileNotFoundError as e:
                raise RuntimeError("LibreOffice is not installed") from e
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                raise Unreadable("file could not be converted") from e
            out = src.with_suffix(f".{to}")
            if not out.exists():
                raise Unreadable("corrupt or password-protected file")
            return out.read_bytes()

    def _excel(self, data: bytes) -> list[Block]:
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
            out: list[Block] = []
            for ws in wb.worksheets:
                if ws.sheet_state != "visible":
                    continue
                for row in ws.iter_rows():
                    for c in row:
                        if c.value is None or str(c.value).strip() == "":
                            continue
                        v = c.value.date().isoformat() if hasattr(c.value, "date") else str(c.value).strip()
                        out.append(Block(len(out) + 1, v, sheet=ws.title, cell=c.coordinate, row=c.row, col=c.column))
                        if len(out) > 50_000:
                            raise Unreadable("too many cells")
            return out
        except Unreadable:
            raise
        except Exception as e:
            raise Unreadable("corrupt or password-protected workbook") from e

    def _csv(self, data: bytes) -> list[Block]:
        t = decode(data)
        # The delimiter is the one that splits the most lines. Decimal commas appear in fewer lines than a real one.
        # csv.Sniffer guesses wrongly on short German files, so it is not used.
        head = [re.sub(r'"[^"]*"', "", x) for x in t.splitlines()[:200] if x.strip()]
        delimiter = max(";\t|,", key=lambda d: sum(d in x for x in head))
        out: list[Block] = []
        try:
            for r, row in enumerate(csv.reader(io.StringIO(t), delimiter=delimiter), 1):
                for c, v in enumerate(row, 1):
                    if v.strip():
                        out.append(Block(len(out) + 1, v.strip(), row=r, col=c))
        except csv.Error as e:
            raise Unreadable("corrupt CSV") from e
        return out


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        best = from_bytes(data).best()
        if best is None:
            raise Unreadable("unknown text encoding") from None
        return str(best)


def text_blocks(t: str) -> list[Block]:
    out: list[Block] = []
    for i, line in enumerate(t.splitlines(), 1):
        if line.strip():
            out.append(Block(len(out) + 1, line.strip(), line=i))
    return out


class LocalLayout:
    """Local stand-in for Document Intelligence: digital PDFs only, no text recognition."""

    def read(self, data: bytes, mime: str) -> list[Block]:
        if mime != "application/pdf":
            raise Unreadable("images need Document Intelligence")
        import pdfplumber
        out: list[Block] = []
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for p in pdf.pages:
                for ln in p.extract_text_lines():
                    out.append(Block(len(out) + 1, ln["text"].strip(), page=p.page_number, box=[
                        round(ln["x0"] / p.width, 5), round(ln["top"] / p.height, 5),
                        round(ln["x1"] / p.width, 5), round(ln["bottom"] / p.height, 5)]))
        if not out:
            raise Unreadable("no text found; scanned pages need Document Intelligence")
        return out


class DocumentIntelligence:
    """The prebuilt layout model."""
    API = "2024-11-30"

    def __init__(self, endpoint: str, credential):
        self.endpoint, self.cred = endpoint.rstrip("/"), credential
        self.http = httpx.Client(timeout=60)

    def _headers(self):
        return {"Authorization": "Bearer " + self.cred.get_token("https://cognitiveservices.azure.com/.default").token}

    def read(self, data: bytes, mime: str) -> list[Block]:
        r = self.http.post(f"{self.endpoint}/documentintelligence/documentModels/prebuilt-layout:analyze",
                           params={"api-version": self.API}, content=data, headers={**self._headers(), "Content-Type": mime})
        if r.status_code == 400:
            raise Unreadable("Document Intelligence refused the file")
        r.raise_for_status()
        url, deadline = r.headers["Operation-Location"], time.monotonic() + 240
        while time.monotonic() < deadline:
            time.sleep(1.5)
            r = self.http.get(url, headers=self._headers())
            if r.status_code == 429:
                continue
            r.raise_for_status()
            body = r.json()
            if body["status"] == "succeeded":
                return self.blocks(body["analyzeResult"])
            if body["status"] == "failed":
                raise Unreadable("Document Intelligence could not read the file")
        raise TimeoutError("Document Intelligence")

    @staticmethod
    def blocks(result: dict) -> list[Block]:
        out: list[Block] = []
        for p in result["pages"]:
            words = p.get("words", [])
            for ln in p.get("lines", []):
                spans = [(s["offset"], s["offset"] + s["length"]) for s in ln["spans"]]
                conf = [w["confidence"] for w in words if any(a <= w["span"]["offset"] < b for a, b in spans)]
                xs, ys = ln["polygon"][0::2], ln["polygon"][1::2]
                out.append(Block(len(out) + 1, ln["content"], min(conf, default=0.0), page=p["pageNumber"], box=[
                    round(min(xs) / p["width"], 5), round(min(ys) / p["height"], 5),
                    round(max(xs) / p["width"], 5), round(max(ys) / p["height"], 5)]))
        if not out:
            raise Unreadable("no text found")
        return out
