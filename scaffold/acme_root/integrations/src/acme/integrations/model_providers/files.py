"""What a call's files may be, by provider: the media types each adapter
sends as an image or a document, the most bytes one file and one call
carry, and the most files one call carries. A provider refuses a whole call
over one file it cannot read, so the engine renders a file past these
bounds as its label and the reason, and the call goes on. Each bound sits
under what its provider documents, which leaves room for the call's text;
the count bounds what a window spends on files.

A file is also told by its first bytes (`matches`): a file whose bytes are
not of the media type it names would be refused by its provider on every
call that carries it."""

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


class FileLimits(InfraModel):
    """What one provider's calls carry of files."""

    image_types: tuple[str, ...]
    document_types: tuple[str, ...]
    max_image_bytes: int = Field(gt=0)
    max_file_bytes: int = Field(gt=0)
    max_files: int = Field(gt=0)
    max_call_bytes: int = Field(gt=0)

    def refusal(self, kind: FileKind, media_type: str, size: int) -> str | None:
        """Why one file of `kind` cannot ride a call to this provider, alone;
        None when it can."""
        types = self.image_types if kind == "image" else self.document_types
        if media_type not in types:
            return f"the model reads no {kind} of type {media_type}"
        most = self.max_image_bytes if kind == "image" else self.max_file_bytes
        if size > most:
            return f"it is {size} bytes, past the {most} the model reads in one {kind}"
        return None


FILE_LIMITS: Mapping[ProviderName, FileLimits] = {
    # One image of 5 MB at most once encoded, and 32 MB a request.
    ProviderName.ANTHROPIC: FileLimits(
        image_types=IMAGES,
        document_types=(PDF, TEXT),
        max_image_bytes=3_750_000,
        max_file_bytes=16 * MIB,
        max_files=20,
        max_call_bytes=16 * MIB,
    ),
    # 50 MB a request, files encoded.
    ProviderName.OPENAI: FileLimits(
        image_types=IMAGES,
        document_types=(PDF,),
        max_image_bytes=16 * MIB,
        max_file_bytes=24 * MIB,
        max_files=20,
        max_call_bytes=24 * MIB,
    ),
}


def kind_of(media_type: str) -> FileKind:
    """How a file of `media_type` is shown to a model: an image, or a
    document."""
    return "image" if media_type.startswith("image/") else "document"


def taken(media_type: str, size: int) -> str | None:
    """Why a file no provider's call could carry is refused; None when at
    least one provider's could."""
    kind = kind_of(media_type)
    if any(limits.refusal(kind, media_type, size) is None for limits in FILE_LIMITS.values()):
        return None
    reading = [
        limits
        for limits in FILE_LIMITS.values()
        if media_type in (limits.image_types if kind == "image" else limits.document_types)
    ]
    if not reading:
        return f"no model reads a file of type {media_type}"
    most = max(
        limits.max_image_bytes if kind == "image" else limits.max_file_bytes for limits in reading
    )
    return f"it is {size} bytes, past the {most} a model reads in one {kind}"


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
