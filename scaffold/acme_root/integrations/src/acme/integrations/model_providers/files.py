"""What a call's files may be, by provider: the media types each adapter
sends as an image or a document, the most bytes one file and one call
carry, the most files one call carries, and the most pages one document
holds. A provider refuses a whole call over one file it cannot read, so
the engine renders a file past these bounds as its label and the reason,
and the call goes on. Each bound sits under what its provider documents,
which leaves room for the call's text; the count bounds what a window
spends on files.

Each row also names the most a provider bills for a file, in input
tokens, which the gate holds: one image at its provider's ceiling for an
image, whatever its size, and a PDF at its pages, each at the ceiling for
a page (`FileLimits.tokens`).

A file is also told by its first bytes (`matches`): a file whose bytes are
not of the media type it names would be refused by its provider on every
call that carries it."""

import re
import zlib
from collections.abc import Mapping
from typing import Literal

from pydantic import Field

from acme.infra.base import InfraModel
from acme.integrations.model_providers.types import ProviderName

FileKind = Literal["image", "document"]

MIB = 1024 * 1024

IMAGES = ("image/gif", "image/jpeg", "image/png", "image/webp")
PDF = "application/pdf"
TEXT = "text/plain"

PAGE_TEXT_TOKENS = 6_000
"""The most a PDF's page is held at for its text: no provider names a
ceiling, so it is twice the densest page Anthropic documents (3,000
tokens). A page past it bills past its hold, which the gate records."""


class FileLimits(InfraModel):
    """What one provider's calls carry of files."""

    image_types: tuple[str, ...]
    document_types: tuple[str, ...]
    max_image_bytes: int = Field(gt=0)
    max_file_bytes: int = Field(gt=0)
    max_files: int = Field(gt=0)
    max_call_bytes: int = Field(gt=0)
    max_pages: int = Field(gt=0)
    image_tokens: int = Field(gt=0)  # the most one image bills, whatever its size
    page_tokens: int = Field(gt=0)  # the most one page of a PDF bills: its image and its text

    def refusal(self, kind: FileKind, media_type: str, size: int) -> str | None:
        """Why one file of `kind` cannot ride a call to this provider, alone;
        None when it can."""
        types = self.image_types if kind == "image" else self.document_types
        if media_type not in types:
            return f"the model reads no {kind} of this type"
        most = self.max_image_bytes if kind == "image" else self.max_file_bytes
        if size > most:
            return f"it is {size} bytes, past the {most} the model reads in one {kind}"
        return None

    def pages_refusal(self, media_type: str, data: bytes) -> str | None:
        """Why a PDF cannot ride a call to this provider by its pages: they
        cannot be counted, or they are past the most it reads; None when it
        can, or when the file is no PDF."""
        if media_type != PDF:
            return None
        return _paged(pdf_pages(data), self.max_pages, "the model")

    def tokens(self, media_type: str, data: bytes) -> int:
        """The most input tokens this provider bills for one file it takes,
        never its bytes as tokens: an image at the ceiling for one image,
        whatever its size; a PDF at its pages, each at the ceiling for a
        page; any other document at its bytes, since a token stands for one
        byte of its text or more."""
        if kind_of(media_type) == "image":
            return self.image_tokens
        if media_type == PDF:
            return (pdf_pages(data) or self.max_pages) * self.page_tokens
        return len(data)


FILE_LIMITS: Mapping[ProviderName, FileLimits] = {
    # One image of 5 MB at most once encoded, and 32 MB a request. A PDF of
    # 100 pages at most under a window of 1M tokens. An image bills
    # ceil(w/28) * ceil(h/28) tokens, downscaled to 4,784 at most on the
    # high-resolution tier; a PDF's page, its image at 1,568 at most on
    # every model, and its text.
    ProviderName.ANTHROPIC: FileLimits(
        image_types=IMAGES,
        document_types=(PDF, TEXT),
        max_image_bytes=3_750_000,
        max_file_bytes=16 * MIB,
        max_files=20,
        max_call_bytes=16 * MIB,
        max_pages=100,
        image_tokens=4_784,
        page_tokens=1_568 + PAGE_TEXT_TOKENS,
    ),
    # 50 MB a request, files encoded. It names no page limit, so a PDF is
    # held to Anthropic's. An image sent with no detail keeps its size, up
    # to 30,000 patches of 32 px, past which it is refused, at 1.2 tokens
    # a patch; a PDF's page, its image within 2,500 patches, and its text.
    ProviderName.OPENAI: FileLimits(
        image_types=IMAGES,
        document_types=(PDF,),
        max_image_bytes=16 * MIB,
        max_file_bytes=24 * MIB,
        max_files=20,
        max_call_bytes=24 * MIB,
        max_pages=100,
        image_tokens=36_000,
        page_tokens=3_000 + PAGE_TEXT_TOKENS,
    ),
}

MOST_CALL_FILES = max(limits.max_files for limits in FILE_LIMITS.values())
"""The most files any provider's call carries."""


def kind_of(media_type: str) -> FileKind:
    """How a file of `media_type` is shown to a model: an image, or a
    document."""
    return "image" if media_type.startswith("image/") else "document"


def taken(media_type: str, data: bytes) -> str | None:
    """Why a file no provider's call could carry is refused, by its media
    type, its size, or its pages; None when at least one provider's
    could."""
    kind, size = kind_of(media_type), len(data)
    reading = [
        limits
        for limits in FILE_LIMITS.values()
        if media_type in (limits.image_types if kind == "image" else limits.document_types)
    ]
    if not reading:
        return f"no model reads a file of type {media_type}"
    sized = [limits for limits in reading if limits.refusal(kind, media_type, size) is None]
    if not sized:
        most = max(
            limits.max_image_bytes if kind == "image" else limits.max_file_bytes
            for limits in reading
        )
        return f"it is {size} bytes, past the {most} a model reads in one {kind}"
    if media_type != PDF:
        return None
    return _paged(pdf_pages(data), max(limits.max_pages for limits in sized), "a model")


def _paged(pages: int | None, most: int, reader: str) -> str | None:
    if pages is None:
        return "its pages cannot be counted"
    if pages > most:
        return f"it has {pages} pages, past the {most} {reader} reads in one document"
    return None


_PAGE = re.compile(rb"/Type\s*/Page(?![A-Za-z0-9#])")
_OBJECT_STREAM = re.compile(rb"/Type\s*/ObjStm(?![A-Za-z0-9#])")
_STREAM = re.compile(rb"stream\r?\n")
_PLAIN_FLATE = re.compile(rb"/Filter\s*(?:/FlateDecode|\[\s*/FlateDecode\s*\])")
INFLATED_MOST = 64 * MIB
"""The most bytes the object streams of one PDF inflate to while its pages
are counted."""


def pdf_pages(data: bytes) -> int | None:
    """The pages a PDF holds, counted from its bytes: each page object, in
    the file or packed in an object stream. None when they cannot be
    counted: no page is found, or an object stream is not plain Flate, does
    not inflate (an encrypted file's), or inflates past `INFLATED_MOST`. A
    page object a later revision of the file replaced counts too, so the
    count is never under the pages a reader finds."""
    if not data.startswith(b"%PDF-"):
        return None
    pages = len(_PAGE.findall(data))
    left = INFLATED_MOST
    for packed in _OBJECT_STREAM.finditer(data):
        opened = data.rfind(b"obj", 0, packed.start())
        begins = _STREAM.search(data, packed.end())
        if opened < 0 or begins is None:
            return None
        head = data[opened : begins.start()]
        if not _PLAIN_FLATE.search(head) or b"/DecodeParms" in head:
            return None
        ends = data.find(b"endstream", begins.end())
        if ends < 0:
            return None
        try:
            inflated = zlib.decompressobj().decompress(data[begins.end() : ends], left + 1)
        except zlib.error:
            return None
        left -= len(inflated)
        if left < 0:
            return None
        pages += len(_PAGE.findall(inflated))
    return pages or None


def matches(media_type: str, data: bytes) -> bool:
    """Whether `data` starts as a file of `media_type` does. Plain text is
    UTF-8."""
    match media_type:
        case "image/png":
            return data.startswith(b"\x89PNG\r\n\x1a\n")
        case "image/jpeg":
            return data.startswith(b"\xff\xd8\xff")
        case "image/gif":
            return data.startswith((b"GIF87a", b"GIF89a"))
        case "image/webp":
            return data.startswith(b"RIFF") and data[8:12] == b"WEBP"
        case "application/pdf":
            return data.startswith(b"%PDF-")
        case "text/plain":
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                return False
            return True
        case _:
            return False
