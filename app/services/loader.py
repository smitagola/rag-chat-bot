import ipaddress
import socket
from pathlib import Path
from urllib.parse import urljoin, urlparse

import docx
import httpx
import pymupdf
import trafilatura
from bs4 import BeautifulSoup

SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}


def load_file_bytes(filename: str, raw: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f'Unsupported file type "{ext}". Allowed: {", ".join(sorted(SUPPORTED_EXTENSIONS))}'
        )

    if ext in {".txt", ".md"}:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        if not text.strip():
            raise ValueError("File is empty.")
        return text

    if ext == ".pdf":
        parts: list[str] = []
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            for page_num, page in enumerate(doc, start=1):
                txt = (page.get_text("text") or "").strip()
                if txt:
                    parts.append(f"## Page {page_num}\n{txt}")
        combined = "\n\n".join(parts).strip()
        if not combined:
            raise ValueError("PDF appears empty or image-only (no extractable text).")
        return combined

    if ext == ".docx":
        from io import BytesIO

        document = docx.Document(BytesIO(raw))
        blocks: list[str] = []
        for para in document.paragraphs:
            txt = para.text.strip()
            if not txt:
                continue
            style_name = (para.style.name or "").lower() if para.style else ""
            if style_name.startswith("heading 1"):
                blocks.append(f"# {txt}")
            elif style_name.startswith("heading 2"):
                blocks.append(f"## {txt}")
            elif style_name.startswith("heading"):
                blocks.append(f"### {txt}")
            else:
                blocks.append(txt)

        for table in document.tables:
            rows_md: list[str] = []
            for r_idx, row in enumerate(table.rows):
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                rows_md.append("| " + " | ".join(cells) + " |")
                if r_idx == 0:
                    rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")
            if rows_md:
                blocks.append("\n".join(rows_md))

        combined = "\n\n".join(blocks).strip()
        if not combined:
            raise ValueError("DOCX appears empty.")
        return combined

    raise ValueError(f"Unsupported extension: {ext}")


def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL must be a valid http:// or https:// address.")

    hostname = parsed.hostname.strip().lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        raise ValueError("Local/internal hostnames are not permitted.")

    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname: {hostname}") from exc

    for _, _, _, _, sockaddr in addr_info:
        ip_str = sockaddr[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("Private or internal IP addresses are not permitted.")


async def load_url(url: str, max_bytes: int = 5 * 1024 * 1024) -> str:
    _validate_public_url(url)

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; FoodDeskSupportBot/1.0)",
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
    }

    current_url = url
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        for _ in range(5):
            _validate_public_url(current_url)
            resp = await client.get(current_url, headers=headers)
            if resp.status_code in {301, 302, 303, 307, 308} and "location" in resp.headers:
                current_url = urljoin(current_url, resp.headers["location"])
                continue
            resp.raise_for_status()
            raw = resp.content[:max_bytes]
            content_type = resp.headers.get("content-type", "").lower()
            html = raw.decode(resp.encoding or "utf-8", errors="replace")
            break
        else:
            raise ValueError("Too many redirects while fetching URL.")

    if "text/plain" in content_type or "text/markdown" in content_type:
        cleaned = html.strip()
        if len(cleaned) < 40:
            raise ValueError("Page text is too short.")
        return cleaned

    extracted = trafilatura.extract(
        html,
        include_tables=True,
        include_formatting=True,
        favor_recall=True,
    )

    if not extracted or len(extracted.strip()) < 80:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "iframe", "aside"]):
            tag.decompose()
        main = soup.find("main") or soup.find("article") or soup.find(attrs={"role": "main"}) or soup.body
        raw_text = main.get_text("\n", strip=True) if main else soup.get_text("\n", strip=True)
        extracted = "\n".join(line.strip() for line in raw_text.splitlines() if line.strip())

    if not extracted or len(extracted.strip()) < 60:
        raise ValueError("Extracted page content is too short or gated behind login.")

    return extracted.strip()
