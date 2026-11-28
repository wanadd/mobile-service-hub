"""Local vCard review. Preserve complete original card records; no device database writes."""
from dataclasses import dataclass
from pathlib import Path
import os
import re
import stat
import tempfile
import quopri
from collections import defaultdict

MAX_BYTES = 32 * 1024 * 1024
MAX_CARDS = 10000


class ContactError(ValueError):
    pass


@dataclass(frozen=True)
class Card:
    raw: bytes
    name: str
    phones: tuple
    emails: tuple
    version: str


@dataclass(frozen=True)
class Book:
    cards: tuple

    @property
    def exact_duplicates(self):
        seen = set()
        duplicates = []
        for i, card in enumerate(self.cards):
            if card.raw in seen:
                duplicates.append(i)
            seen.add(card.raw)
        return tuple(duplicates)

    @property
    def possible_duplicates(self):
        groups = defaultdict(set)
        for i, card in enumerate(self.cards):
            for phone in card.phones:
                key = phone_key(phone)
                if key:
                    groups[key].add(i)
        return tuple(tuple(sorted(indices)) for indices in sorted(
            {tuple(sorted(v)) for v in groups.values() if len(v) > 1}))


def phone_key(value):
    """Comparison only; never rewrite phone values or infer a country."""
    value = value.strip()
    if value.lower().startswith("tel:"):
        value = value[4:]
    if not re.fullmatch(r"\+?[0-9() .-]+", value):
        return None
    digits = re.sub(r"[^0-9]", "", value)
    if not 7 <= len(digits) <= 15:
        return None
    return ("+" if value.startswith("+") else "") + digits


def display_text(header, value):
    if b"ENCODING=QUOTED-PRINTABLE" in header.upper():
        value = quopri.decodestring(value)
    charset = re.search(rb"(?:^|;)CHARSET=([A-Za-z0-9_-]+)(?:;|$)", header, re.I)
    encoding = charset[1].decode("ascii") if charset else "utf-8"
    try:
        decoded = value.decode(encoding)
    except (LookupError, UnicodeError):
        # A malformed/unsupported display encoding must not alter raw data.
        decoded = value.decode("utf-8", errors="replace")
    decoded = re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1].lower() == "n" else m[1], decoded)
    return "".join(c if c.isprintable() else " " for c in decoded)[:1024]


def parse_card(lines):
    logical = []
    for line in lines[1:-1]:
        if line.startswith((b" ", b"\t")) and logical:
            if b"ENCODING=QUOTED-PRINTABLE" in logical[-1].upper().split(b":", 1)[0] and logical[-1].endswith(b"="):
                logical[-1] = logical[-1][:-1] + line[1:]
            else:
                logical[-1] += line[1:]
        elif logical and logical[-1].endswith(b"=") and b"ENCODING=QUOTED-PRINTABLE" in logical[-1].upper().split(b":", 1)[0]:
            logical[-1] = logical[-1][:-1] + line
        else:
            logical.append(line)
    fields = defaultdict(list)
    for line in logical:
        header, sep, value = line.partition(b":")
        if not sep:
            continue  # e.g. legacy unindented base64 PHOTO continuation
        prop = header.split(b";", 1)[0].split(b".")[-1].upper()
        if prop in (b"FN", b"N", b"TEL", b"EMAIL", b"VERSION"):
            fields[prop].append(display_text(header, value))
    versions = fields[b"VERSION"]
    if len(versions) != 1 or versions[0] not in ("2.1", "3.0", "4.0"):
        raise ContactError("Unsupported or missing vCard version")
    name = next((s for s in fields[b"FN"] if s.strip()), "")
    if not name:
        name = " ".join(s for s in (fields[b"N"][0].split(";") if fields[b"N"] else []) if s)
    return Card(b"\r\n".join(lines) + b"\r\n", name or "Без имени",
                tuple(fields[b"TEL"]), tuple(fields[b"EMAIL"]), versions[0])


def parse(data):
    if not isinstance(data, bytes) or len(data) > MAX_BYTES:
        raise ContactError("VCF size limit exceeded")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    if b"\x00" in data:
        raise ContactError("Unsupported VCF encoding")
    lines = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
    cards, current = [], None
    for line in lines:
        if line.upper() == b"BEGIN:VCARD":
            if current is not None:
                raise ContactError("Nested vCard")
            current = [line]
        elif line.upper() == b"END:VCARD":
            if current is None:
                raise ContactError("Unexpected end of vCard")
            current.append(line)
            cards.append(parse_card(current))
            if len(cards) > MAX_CARDS:
                raise ContactError("Contact count limit exceeded")
            current = None
        elif current is not None:
            current.append(line)
        elif line.strip():
            raise ContactError("Unexpected data outside vCard")
    if current is not None or not cards:
        raise ContactError("Incomplete or empty VCF")
    return Book(tuple(cards))


def load(path, *, owner_confirmed=False):
    if owner_confirmed is not True:
        raise ContactError("Consent required")
    path = Path(path).expanduser()
    if path.suffix.lower() != ".vcf" or path.is_symlink():
        raise ContactError("Choose a regular VCF file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ContactError("Choose a regular VCF file")
        data = f.read(MAX_BYTES + 1)
    return parse(data)


def save(book, path, *, owner_confirmed=False, remove_exact=False):
    if owner_confirmed is not True:
        raise ContactError("Consent required")
    path = Path(path).expanduser()
    if path.suffix.lower() != ".vcf":
        raise ContactError("Choose a VCF filename")
    parent = path.parent.resolve(strict=True)
    destination = parent / path.name
    if destination.exists() or destination.is_symlink():
        raise ContactError("Destination exists")
    excluded = set(book.exact_duplicates) if remove_exact else set()
    cards = [card for i, card in enumerate(book.cards) if i not in excluded]
    if not cards:
        raise ContactError("No contacts to save")
    with tempfile.TemporaryDirectory(prefix=".msh-vcf-", dir=parent) as temp:
        staged = Path(temp) / "contacts.vcf"
        with staged.open("xb") as f:
            for card in cards:
                f.write(card.raw)
            f.flush()
            os.fsync(f.fileno())
        staged.chmod(0o600)
        result = load(staged, owner_confirmed=True)
        if result.cards != tuple(cards):
            raise ContactError("Verification failed")
        os.link(staged, destination)
    return {"count": len(cards), "removed": len(excluded)}
