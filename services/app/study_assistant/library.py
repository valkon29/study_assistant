import asyncio
import ipaddress
import os
import re
import socket
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol
from urllib.parse import unquote
from uuid import UUID, uuid4, uuid5

import httpx
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PyPdfError

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 500
MAX_CHUNKS = 1600
CHUNK_SIZE = 2200
CHUNK_OVERLAP = 180
# Script-rendered pages (video hosts, social posts, JS blogs) leave only a
# site footer after parsing; a real article has far more text than this.
MIN_WEB_TEXT = 500
CATALOG_HOST = "study-catalog.invalid"

ResourceOrigin = Literal["upload", "added_url", "discovered"]
ResourceKind = Literal["pdf", "web", "text"]
ResourceStatus = Literal["queued", "processing", "ready", "failed"]


class LibraryError(ValueError):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class Resource(BaseModel):
    id: UUID
    goal_id: UUID
    learner_id: int
    title: str
    file_name: str
    kind: ResourceKind
    origin: ResourceOrigin
    course_material: bool
    status: ResourceStatus
    object_key: str | None = None
    content_sha256: str | None = None
    canonical_url: str | None = None
    resolved_url: str | None = None
    content_type: str | None = None
    error_code: str | None = None
    retryable: bool = False
    created_at: datetime | None = None


class Locator(BaseModel):
    page: int | None = None
    heading: str | None = None
    anchor: str | None = None


class Evidence(BaseModel):
    chunk_id: UUID
    resource_id: UUID
    title: str
    text: str
    locator: Locator
    url: str | None = None


class SearchResult(BaseModel):
    url: str
    title: str
    snippet: str = ""


@dataclass(frozen=True)
class Download:
    data: bytes
    content_type: str
    url: str


class BlobStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalBlobStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = PurePosixPath(key)
        if path.is_absolute() or not path.parts or ".." in path.parts:
            raise ValueError("Invalid object key.")
        return self.root.joinpath(*path.parts)

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temp_path = Path(stream.name)
                stream.write(data)
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class WebSearch(Protocol):
    async def search(
        self, query: str, language: str = "en", limit: int = 3
    ) -> list[SearchResult]: ...


BUNDLED_COURSE_SYLLABUS = b"""# Probability basics

Begin with outcomes, events, and the meaning of a probability between zero and one.

# Bayes rule

Then update a prior probability with new evidence using a likelihood and the probability
of observing that evidence.
"""

BUNDLED_COURSE_NOTES = b"""# Probability basics

A probability is between zero and one. Probability zero marks an impossible event
in a finite sample space and probability one marks an event that will always happen.
In a fair six-sided die roll the sample space contains six equally likely outcomes.
The event 'roll an even number' has three favorable outcomes, so it has probability
three divided by six, or one half. The probability of an event and its complement
always add up to one.

# Bayes rule

Bayes rule updates a prior probability after observing evidence. It says that P(A|B)
equals P(B|A) times P(A) divided by P(B), when P(B) is greater than zero. P(A) is the
prior, P(B|A) is the likelihood of the evidence under the hypothesis, and P(A|B) is
the posterior. The denominator is the probability of observing the evidence as a whole.
For example, if one in ten items is defective and a signal is more frequent for
defective items, Bayes rule combines the base rate and signal reliability to infer
the probability that a signaled item is defective.
"""

_CATALOG = {
    "embeddings": (
        "Embeddings",
        "Embeddings represent items, such as words or documents, as vectors. "
        "Each vector uses a fixed number of numeric coordinates. A useful embedding "
        "puts representations of semantically similar items near one another. "
        "Cosine similarity compares the direction of two vectors.",
    ),
    "dense-retrieval": (
        "Dense retrieval",
        "Dense retrieval represents queries and documents as vectors and ranks "
        "document vectors by similarity to a query vector. A higher cosine "
        "similarity usually means a document is ranked earlier. Dense retrieval "
        "can identify related terms even when their spellings differ.",
    ),
    "ranking-metrics": (
        "Ranking metrics",
        "Ranking metrics compare the quality of a ranked list. Precision at k "
        "reports the share of the first k results that are relevant. Recall at k "
        "reports the share of all relevant items found in those first k results. "
        "Reciprocal rank is the inverse rank of the first relevant item.",
    ),
    "retrieval-evaluation": (
        "Retrieval evaluation",
        "Retrieval evaluation compares ranked results against relevance judgments "
        "for the query. For example, rank two retrieval systems on a fixed set of "
        "queries and compare precision at five using the same judged relevant "
        "documents. A system is evaluated on held-out queries to measure whether "
        "its choices generalize.",
    ),
    "attention-masking": (
        "Attention masking",
        "Attention masking prevents attention to padding or future tokens. "
        "A padding mask excludes filler tokens, and a causal mask excludes positions "
        "after the current token. Before softmax, the excluded attention logits "
        "are assigned a very negative value so their weights become zero.",
    ),
}


class BundledSearch:
    async def search(
        self, query: str, language: str = "en", limit: int = 3
    ) -> list[SearchResult]:
        words = set(re.findall(r"\w+", query.casefold()))
        ranked = []
        for slug, (title, body) in _CATALOG.items():
            title_words = set(re.findall(r"\w+", title.casefold()))
            body_words = set(re.findall(r"\w+", body.casefold()))
            score = 5 * len(words & title_words) + len(words & body_words)
            if score:
                ranked.append(
                    (
                        score,
                        SearchResult(
                            url=f"https://{CATALOG_HOST}/{slug}.md",
                            title=title,
                            snippet=body,
                        ),
                    )
                )
        ranked.sort(key=lambda entry: entry[0], reverse=True)
        return [entry for _, entry in ranked[:limit]]


class TavilySearch:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def search(
        self, query: str, language: str = "en", limit: int = 3
    ) -> list[SearchResult]:
        try:
            response = await self.client.post(
                "/search",
                json={"query": query, "search_depth": "basic", "max_results": limit},
            )
            response.raise_for_status()
            return [
                SearchResult(
                    url=result["url"],
                    title=(result.get("title") or result["url"])[:200],
                    snippet=(result.get("content") or "")[:1200],
                )
                for result in response.json()["results"][:limit]
            ]
        except (httpx.HTTPError, TypeError, ValueError, KeyError) as exc:
            raise LibraryError(
                "search_failed", "Веб-поиск недоступен.", retryable=True
            ) from exc


def _normalize_url(value: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
    except (TypeError, ValueError, httpx.InvalidURL) as exc:
        raise LibraryError("invalid_url", "Введите корректную публичную ссылку.") from exc
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
        raise LibraryError("invalid_url", "Введите публичную HTTP- или HTTPS-ссылку.")
    url = url.copy_with(fragment=None)
    if len(str(url).encode()) > 2000:
        raise LibraryError("invalid_url", "Ссылка на источник слишком длинная.")
    return url


async def _public_destination(url: httpx.URL) -> str:
    host = url.raw_host.decode("ascii")
    addresses = await asyncio.get_running_loop().getaddrinfo(
        host,
        url.port or (443 if url.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    candidates = [ipaddress.ip_address(address[4][0]) for address in addresses]
    if not candidates or any(
        not candidate.is_global or candidate.is_multicast or candidate.is_reserved
        for candidate in candidates
    ):
        raise LibraryError(
            "non_public_url", "Ссылка должна вести на публичный адрес."
        )
    return str(min(candidates, key=lambda candidate: candidate.version))


def _check_size(size: int) -> None:
    if size > MAX_FILE_BYTES:
        raise LibraryError("file_too_large", "Файл превышает лимит 20 МБ.")


async def download_public(value: str) -> Download:
    url = _normalize_url(value)
    try:
        async with (
            asyncio.timeout(18),
            httpx.AsyncClient(
                timeout=8,
                trust_env=False,
                follow_redirects=False,
                limits=httpx.Limits(max_keepalive_connections=0),
            ) as client,
        ):
            for _ in range(5):
                address = await _public_destination(url)
                # Pin the connection to the checked address while preserving hostname verification.
                async with client.stream(
                    "GET",
                    url.copy_with(host=address),
                    headers={
                        "Host": url.netloc.decode("ascii"),
                        "Accept-Encoding": "identity",
                    },
                    extensions={"sni_hostname": url.raw_host.decode("ascii")},
                ) as response:
                    if response.has_redirect_location:
                        url = _normalize_url(
                            str(url.join(response.headers["location"]))
                        )
                        continue
                    response.raise_for_status()
                    if (
                        response.headers.get("content-encoding", "identity")
                        != "identity"
                    ):
                        raise LibraryError(
                            "unsupported_format", "Сервер вернул сжатые данные."
                        )
                    length = response.headers.get("content-length", "")
                    if length.isascii() and length.isdigit():
                        if len(length) > 10:
                            raise LibraryError(
                                "file_too_large", "The file exceeds the 20 MB limit."
                            )
                        _check_size(int(length))
                    data = bytearray()
                    async for part in response.aiter_raw():
                        _check_size(len(data) + len(part))
                        data.extend(part)
                    return Download(
                        bytes(data),
                        response.headers.get("content-type", ""),
                        str(url),
                    )
    except httpx.InvalidURL as exc:
        raise LibraryError(
            "invalid_url", "Сайт вернул некорректный редирект."
        ) from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        raise LibraryError(
            "download_failed",
            "Сайт не предоставил файл.",
            retryable=status == 429 or status >= 500,
        ) from exc
    except (httpx.RequestError, socket.gaierror, TimeoutError) as exc:
        raise LibraryError(
            "download_failed", "Не удалось скачать источник.", retryable=True
        ) from exc
    raise LibraryError("too_many_redirects", "Слишком много редиректов по ссылке.")


def _clean_name(name: str) -> str:
    return PurePosixPath(name.replace("\\", "/")).name.replace("\x00", "").strip()[:240]


def _file_type(
    file_name: str, data: bytes, content_type: str
) -> tuple[ResourceKind, str]:
    _check_size(len(data))
    mime = content_type.split(";", 1)[0].strip().lower()
    extension = PurePosixPath(file_name).suffix.lower()
    if data.startswith(b"%PDF-"):
        return "pdf", "application/pdf"
    if mime == "application/pdf" or extension == ".pdf":
        raise LibraryError(
            "unreadable_pdf", "В файле нет читаемого PDF."
        )
    if mime in {"text/html", "application/xhtml+xml"}:
        return "web", mime
    if mime in {"text/plain", "text/markdown", "text/x-markdown"}:
        return "text", "text/markdown" if extension in {".md", ".markdown"} else mime
    if mime in {"", "application/octet-stream"}:
        if extension == ".txt":
            return "text", "text/plain"
        if extension in {".md", ".markdown"}:
            return "text", "text/markdown"
        if extension in {".html", ".htm"}:
            return "web", "text/html"
    raise LibraryError(
        "unsupported_format", "Используйте PDF, текстовый или Markdown-файл либо публичную веб-страницу."
    )


def _markdown_sections(text: str) -> Iterable[tuple[str, Locator]]:
    heading = None
    lines: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if match:
            if lines or heading:
                yield "\n".join(lines), Locator(heading=heading)
            heading = match.group(1).strip()[:240]
            lines = []
        else:
            lines.append(line)
    if lines or heading:
        yield "\n".join(lines), Locator(heading=heading)


class _ArticleParser(HTMLParser):
    _hidden_tags = {"head", "script", "style", "nav", "footer", "noscript", "svg"}
    _heading_tags = {"h1", "h2", "h3", "h4", "h5", "h6"}
    _boundary_tags = {"p", "div", "br", "li", "tr", "td", "section", "article"}

    def __init__(self) -> None:
        super().__init__()
        self.sections: list[tuple[str, Locator]] = []
        self.parts: list[str] = []
        self.locator = Locator()
        self.hidden: list[str] = []
        self.heading_tag: str | None = None
        self.heading_anchor: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._hidden_tags:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in self._heading_tags:
            self._flush()
            self.heading_tag = tag
            self.heading_anchor = dict(attrs).get("id")
        if tag in self._boundary_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag == self.heading_tag:
            heading = " ".join("".join(self.parts).split())
            self.locator = Locator(
                heading=heading[:240] or None,
                anchor=(self.heading_anchor or "")[:240] or None,
            )
            self.heading_tag = None
            self.parts.clear()
        elif tag in self._boundary_tags:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)

    def _flush(self) -> None:
        text = "".join(self.parts)
        if text.strip():
            self.sections.append((text, self.locator))
        self.parts.clear()

    def close(self) -> None:
        super().close()
        self._flush()


def _pdf_sections(data: bytes) -> Iterable[tuple[str, Locator]]:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise LibraryError("encrypted_pdf", "Загрузите незашифрованный PDF.")
        if len(reader.pages) > MAX_PAGES:
            raise LibraryError(
                "file_too_large", "Разделите PDF: не более 500 страниц на файл."
            )
        for number, page in enumerate(reader.pages, start=1):
            # Syllabus agendas often put several numbered sections on one PDF page.
            heading = None
            lines: list[str] = []
            for line in (page.extract_text() or "").splitlines():
                section = re.fullmatch(
                    r"\s*(?:(?:week|lecture|module|unit|lesson|topic|section)\s+\d{1,3}"
                    r"\s*[:.\-–]|\d{1,2}[.)])\s+(.{3,120}?)\s*",
                    line,
                    re.IGNORECASE,
                )
                if section:
                    if lines or heading:
                        yield "\n".join(lines), Locator(page=number, heading=heading)
                    heading = section[1]
                    lines = [line]
                else:
                    lines.append(line)
            if lines or heading:
                yield "\n".join(lines), Locator(page=number, heading=heading)
    except LibraryError:
        raise
    except (
        PyPdfError,
        RecursionError,
        ValueError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
    ) as exc:
        raise LibraryError("unreadable_pdf", "Не удалось прочитать этот PDF.") from exc


def _sections(
    data: bytes, kind: ResourceKind, content_type: str
) -> Iterable[tuple[str, Locator]]:
    if kind == "pdf":
        yield from _pdf_sections(data)
        return
    if kind == "web":
        charset = re.search(
            r"charset\s*=\s*['\"]?([\w-]+)", content_type, re.IGNORECASE
        )
        try:
            text = data.decode(
                charset.group(1) if charset else "utf-8-sig", errors="replace"
            )
        except (LookupError, ValueError):
            text = data.decode("utf-8-sig", errors="replace")
        parser = _ArticleParser()
        parser.feed(text.replace("\x00", " "))
        parser.close()
        yield from parser.sections
        return
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise LibraryError(
            "unreadable_text", "Сохраните текст и Markdown в кодировке UTF-8."
        ) from exc
    yield from _markdown_sections(text.replace("\x00", " "))


def _extract(
    data: bytes, kind: ResourceKind, content_type: str
) -> list[tuple[str, Locator]]:
    chunks = []
    for section, locator in _sections(data, kind, content_type):
        text = " ".join(section.replace("\x00", " ").split()) or locator.heading or ""
        start = 0
        while start < len(text):
            end = min(start + CHUNK_SIZE, len(text))
            if end < len(text):
                space = text.rfind(" ", end - CHUNK_OVERLAP, end)
                if space != -1:
                    end = space
            chunks.append((text[start:end].strip(), locator))
            if len(chunks) > MAX_CHUNKS:
                raise LibraryError(
                    "file_too_large", "Разделите этот источник на файлы поменьше."
                )
            if end == len(text):
                break
            start = end - CHUNK_OVERLAP
            space = text.find(" ", start, end)
            if space != -1:
                start = space + 1
    if kind == "web" and len(" ".join(text for text, _ in chunks)) < MIN_WEB_TEXT:
        raise LibraryError(
            "no_text",
            "На странице нет текста статьи: возможно, он загружается скриптом. "
            "Добавьте другую ссылку или загрузите файл.",
        )
    if not chunks:
        raise LibraryError(
            "no_text",
            "Читаемый текст не найден. Для отсканированного PDF загрузите версию с выделяемым текстом.",
        )
    return chunks


def _evidence(row: dict) -> Evidence:
    url = row["resolved_url"] or row["canonical_url"]
    if url and httpx.URL(url).host == CATALOG_HOST:
        url = None
    return Evidence(
        chunk_id=row["chunk_id"],
        resource_id=row["resource_id"],
        title=row["title"],
        text=row["text"],
        url=url,
        locator=Locator(page=row["page"], heading=row["heading"], anchor=row["anchor"]),
    )


def _excluded_pattern(terms: Sequence[str]) -> str | None:
    words = [re.escape(term.strip()) for term in terms if term.strip()]
    if not words:
        return None
    return r"(?<![[:alnum:]_])(?:" + "|".join(words) + r")(?![[:alnum:]_])"


_EVIDENCE_COLUMNS = """
    SELECT c.id AS chunk_id, c.resource_id, c.text, c.page, c.heading, c.anchor,
        r.title, r.canonical_url, r.resolved_url
    FROM mvp_chunks c
    JOIN mvp_resources r ON r.id = c.resource_id
"""

_EVIDENCE_SCOPE = """
    WHERE r.learner_id = %s AND r.goal_id = %s AND r.status = 'ready'
        AND (NOT %s OR r.course_material)
        AND (
            %s::text IS NULL
            OR concat_ws(' ', r.title, c.heading, c.text) !~* %s::text
        )
"""


class Library:
    def __init__(
        self,
        conninfo: str,
        blob_store: BlobStore,
        *,
        search: WebSearch | None = None,
        fetch: Callable[[str], Awaitable[Download]] | None = None,
    ) -> None:
        self.conninfo = conninfo
        self.blob_store = blob_store
        self.search_provider = search if search is not None else BundledSearch()
        self.fetch = fetch if fetch is not None else download_public

    async def register_upload(
        self,
        learner_id: int,
        goal_id: UUID,
        filename: str,
        data: bytes,
        *,
        course_material: bool = False,
    ) -> Resource:
        name = _clean_name(filename)
        if not name or PurePosixPath(name).suffix.lower() not in {
            ".pdf",
            ".txt",
            ".md",
            ".markdown",
        }:
            raise LibraryError(
                "unsupported_format", "Загрузите документ PDF, TXT или Markdown."
            )
        kind, content_type = _file_type(name, data, "")
        resource_id = uuid4()
        key = self._object_key(learner_id, goal_id, resource_id)
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                INSERT INTO mvp_resources (
                    id, learner_id, goal_id, title, file_name, kind, origin,
                    course_material, object_key, content_sha256, content_type
                )
                SELECT %s, %s, %s, %s, %s, %s, 'upload', %s, %s, %s, %s
                FROM mvp_goals WHERE learner_id = %s AND id = %s
                ON CONFLICT (learner_id, goal_id, content_sha256) WHERE origin = 'upload'
                DO UPDATE SET course_material = mvp_resources.course_material OR EXCLUDED.course_material
                RETURNING *
                """,
                (
                    resource_id,
                    learner_id,
                    goal_id,
                    name,
                    name,
                    kind,
                    course_material,
                    key,
                    sha256(data).hexdigest(),
                    content_type,
                    learner_id,
                    goal_id,
                ),
            )
            row = await cursor.fetchone()
            if row is None:
                raise LibraryError("goal_not_found", "Эта учебная цель недоступна.")
            if row["id"] == resource_id:
                await self._put(key, data)
        return Resource.model_validate(row)

    async def register_url(
        self,
        learner_id: int,
        goal_id: UUID,
        url: str,
        *,
        title: str | None = None,
        course_material: bool = False,
        origin: Literal["added_url", "discovered"] = "added_url",
    ) -> Resource:
        normalized = _normalize_url(url)
        name = _clean_name(unquote(normalized.path)) or normalized.host
        display_title = (title or name).replace("\x00", "").strip()[:240] or name
        kind = "pdf" if name.lower().endswith(".pdf") else "web"
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                INSERT INTO mvp_resources (
                    id, learner_id, goal_id, title, file_name, kind, origin, course_material, canonical_url
                )
                SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s
                FROM mvp_goals WHERE learner_id = %s AND id = %s
                ON CONFLICT (learner_id, goal_id, canonical_url)
                DO UPDATE SET course_material = mvp_resources.course_material OR EXCLUDED.course_material
                RETURNING *
                """,
                (
                    uuid4(),
                    learner_id,
                    goal_id,
                    display_title,
                    name,
                    kind,
                    origin,
                    course_material,
                    str(normalized),
                    learner_id,
                    goal_id,
                ),
            )
            row = await cursor.fetchone()
            if row is None:
                raise LibraryError("goal_not_found", "Эта учебная цель недоступна.")
        return Resource.model_validate(row)

    async def _put(self, key: str, data: bytes) -> None:
        try:
            await asyncio.to_thread(self.blob_store.put, key, data)
        except OSError as exc:
            raise LibraryError(
                "storage_failed", "Не удалось сохранить исходный файл.", retryable=True
            ) from exc

    @staticmethod
    def _object_key(learner_id: int, goal_id: UUID, resource_id: UUID) -> str:
        return f"{learner_id}/{goal_id}/{resource_id}"

    async def _load(self, resource: Resource) -> Download:
        if resource.object_key is not None:
            try:
                data = await asyncio.to_thread(self.blob_store.get, resource.object_key)
            except OSError as exc:
                raise LibraryError(
                    "storage_failed",
                    "Исходный файл недоступен.",
                    retryable=True,
                ) from exc
            return Download(
                data, resource.content_type or "", resource.canonical_url or ""
            )
        url = _normalize_url(resource.canonical_url or "")
        if url.host == CATALOG_HOST:
            document = _CATALOG.get(PurePosixPath(url.path).stem)
            if document is None:
                raise LibraryError(
                    "resource_not_found", "Этот пример источника недоступен."
                )
            title, body = document
            return Download(
                f"# {title}\n\n{body}\n".encode(), "text/markdown", str(url)
            )
        return await self.fetch(str(url))

    async def ingest(
        self, learner_id: int, goal_id: UUID, resource_id: UUID
    ) -> Resource:
        selector = (learner_id, goal_id, resource_id)
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                SELECT * FROM mvp_resources
                WHERE learner_id = %s AND goal_id = %s AND id = %s FOR UPDATE
                """,
                selector,
            )
            row = await cursor.fetchone()
            if row is None:
                raise LibraryError("resource_not_found", "Этот источник недоступен.")
            resource = Resource.model_validate(row)
            if resource.status == "ready":
                return resource
            await conn.execute(
                """
                UPDATE mvp_resources SET status = 'processing', error_code = NULL, retryable = false
                WHERE learner_id = %s AND goal_id = %s AND id = %s
                """,
                selector,
            )
        try:
            download = await self._load(resource)
            source_name = (
                _clean_name(unquote(httpx.URL(download.url).path)) or resource.file_name
            )
            kind, content_type = _file_type(
                source_name, download.data, download.content_type
            )
            sections = await asyncio.to_thread(
                _extract, download.data, kind, download.content_type or content_type
            )
            return await self._finish(resource, download, kind, content_type, sections)
        except LibraryError as exc:
            async with await AsyncConnection.connect(
                self.conninfo, row_factory=dict_row
            ) as conn:
                await conn.execute(
                    """
                    UPDATE mvp_resources
                    SET status = 'failed', error_code = %s, retryable = %s
                    WHERE learner_id = %s AND goal_id = %s AND id = %s AND status <> 'ready'
                    """,
                    (exc.code, exc.retryable, *selector),
                )
            return await self.get_resource(learner_id, goal_id, resource_id)

    async def _finish(
        self,
        resource: Resource,
        download: Download,
        kind: ResourceKind,
        content_type: str,
        sections: list[tuple[str, Locator]],
    ) -> Resource:
        selector = (resource.learner_id, resource.goal_id, resource.id)
        key = resource.object_key or self._object_key(*selector)
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                """
                SELECT * FROM mvp_resources
                WHERE learner_id = %s AND goal_id = %s AND id = %s FOR UPDATE
                """,
                selector,
            )
            row = await cursor.fetchone()
            if row is None:
                raise LibraryError("resource_not_found", "Этот источник недоступен.")
            if row["status"] == "ready":
                return Resource.model_validate(row)
            if not resource.object_key:
                await self._put(key, download.data)
            await conn.cursor().executemany(
                """
                INSERT INTO mvp_chunks (id, resource_id, ordinal, text, page, heading, anchor)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        uuid5(resource.id, str(ordinal)),
                        resource.id,
                        ordinal,
                        text,
                        locator.page,
                        locator.heading,
                        locator.anchor,
                    )
                    for ordinal, (text, locator) in enumerate(sections)
                ],
            )
            cursor = await conn.execute(
                """
                UPDATE mvp_resources
                SET status = 'ready', object_key = %s, content_sha256 = %s, kind = %s,
                    content_type = %s, resolved_url = %s, error_code = NULL, retryable = false
                WHERE learner_id = %s AND goal_id = %s AND id = %s
                RETURNING *
                """,
                (
                    key,
                    sha256(download.data).hexdigest(),
                    kind,
                    content_type,
                    download.url or None,
                    *selector,
                ),
            )
            return Resource.model_validate(await cursor.fetchone())

    async def get_resource(
        self, learner_id: int, goal_id: UUID, resource_id: UUID
    ) -> Resource:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                "SELECT * FROM mvp_resources WHERE learner_id = %s AND goal_id = %s AND id = %s",
                (learner_id, goal_id, resource_id),
            )
            row = await cursor.fetchone()
        if row is None:
            raise LibraryError("resource_not_found", "Этот источник недоступен.")
        return Resource.model_validate(row)

    async def list_resources(self, learner_id: int, goal_id: UUID) -> list[Resource]:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(
                "SELECT * FROM mvp_resources WHERE learner_id = %s AND goal_id = %s ORDER BY created_at, id",
                (learner_id, goal_id),
            )
            return [Resource.model_validate(row) for row in await cursor.fetchall()]

    async def read_file(
        self, learner_id: int, goal_id: UUID, resource_id: UUID
    ) -> tuple[Resource, bytes] | None:
        resource = await self.get_resource(learner_id, goal_id, resource_id)
        if resource.object_key is None:
            return None
        download = await self._load(resource)
        return resource, download.data

    async def search(
        self, query: str, language: str = "en", limit: int = 3
    ) -> list[SearchResult]:
        if not query.strip() or limit <= 0:
            return []
        return await self.search_provider.search(query[:500], language, min(limit, 10))

    async def discover(
        self,
        learner_id: int,
        goal_id: UUID,
        query: str,
        *,
        language: str = "en",
        limit: int = 3,
    ) -> list[Resource]:
        # Many pages fail to download or render their text with scripts, so
        # ask for spare results and keep going until enough of them are ready.
        resources = []
        for result in await self.search(query, language, limit * 3):
            if sum(resource.status == "ready" for resource in resources) >= limit:
                break
            try:
                resource = await self.register_url(
                    learner_id,
                    goal_id,
                    result.url,
                    title=result.title,
                    origin="discovered",
                )
            except LibraryError as exc:
                if exc.code == "invalid_url":
                    continue
                raise
            if all(previous.id != resource.id for previous in resources):
                resources.append(await self.ingest(learner_id, goal_id, resource.id))
        return resources

    async def _query(self, query: str, params: tuple) -> list[Evidence]:
        async with await AsyncConnection.connect(
            self.conninfo, row_factory=dict_row
        ) as conn:
            cursor = await conn.execute(query, params)
            return [_evidence(row) for row in await cursor.fetchall()]

    async def retrieve(
        self,
        learner_id: int,
        goal_id: UUID,
        query: str,
        *,
        course_only: bool = False,
        excluded_terms: Sequence[str] = (),
        preferred_chunk_ids: Sequence[UUID] = (),
        limit: int = 6,
    ) -> list[Evidence]:
        pattern = _excluded_pattern(excluded_terms)
        preferred = list(preferred_chunk_ids)
        return await self._query(
            "WITH query AS ("
            "    SELECT websearch_to_tsquery('simple', %s) AS exact,"
            "        to_tsquery('simple', coalesce(string_agg(quote_literal(term), ' | '), '')) AS any_term"
            "    FROM unnest(tsvector_to_array(to_tsvector('simple', %s))) AS terms(term)"
            ")"
            + _EVIDENCE_COLUMNS
            + " CROSS JOIN query "
            + _EVIDENCE_SCOPE
            + """
                AND (c.search_vector @@ query.any_term OR c.id = ANY(%s::uuid[]))
            ORDER BY array_position(%s::uuid[], c.id) NULLS LAST,
                r.course_material DESC, c.search_vector @@ query.exact DESC, ts_rank(c.search_vector, query.any_term) DESC,
                r.id, c.ordinal
            LIMIT %s
            """,
            (
                query[:1000],
                query[:1000],
                learner_id,
                goal_id,
                course_only,
                pattern,
                pattern,
                preferred,
                preferred,
                min(max(limit, 0), 30),
            ),
        )

    async def evidence_by_ids(
        self,
        learner_id: int,
        goal_id: UUID,
        chunk_ids: Sequence[UUID],
        *,
        course_only: bool = False,
        excluded_terms: Sequence[str] = (),
    ) -> list[Evidence]:
        if not chunk_ids:
            return []
        ids = list(chunk_ids)
        pattern = _excluded_pattern(excluded_terms)
        return await self._query(
            _EVIDENCE_COLUMNS
            + _EVIDENCE_SCOPE
            + " AND c.id = ANY(%s::uuid[]) ORDER BY array_position(%s::uuid[], c.id)",
            (learner_id, goal_id, course_only, pattern, pattern, ids, ids),
        )

    async def syllabus_evidence(
        self,
        learner_id: int,
        goal_id: UUID,
        resource_id: UUID,
        *,
        excluded_terms: Sequence[str] = (),
        limit: int = 20,
    ) -> list[Evidence]:
        pattern = _excluded_pattern(excluded_terms)
        return await self._query(
            _EVIDENCE_COLUMNS
            + _EVIDENCE_SCOPE
            + " AND r.id = %s ORDER BY c.ordinal LIMIT %s",
            (
                learner_id,
                goal_id,
                True,
                pattern,
                pattern,
                resource_id,
                min(max(limit, 0), 30),
            ),
        )
