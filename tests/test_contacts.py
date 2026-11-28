import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from msh.contacts import ContactError, parse, load, save, phone_key
from msh.connection import APPLE, Status
from msh.workbench import ServiceSession, ConnectionLost


def card(name="Тест", tel="+7 (900) 000-00-00", extra="", version="3.0"):
    return (f"BEGIN:VCARD\r\nVERSION:{version}\r\nFN:{name}\r\nTEL:{tel}\r\n"
            + extra + "END:VCARD\r\n").encode("utf-8")


class ContactsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "contacts.vcf"
        self.original = card(extra="EMAIL:test@example.invalid\r\nNOTE:synthetic\r\nPHOTO;ENCODING=b:YWJj\r\n")
        self.source.write_bytes(self.original)

    def test_preserve_raw_fields(self):
        book = load(self.source, owner_confirmed=True)
        self.assertEqual(book.cards[0].name, "Тест")
        self.assertEqual(book.cards[0].raw, self.original)
        self.assertEqual(book.cards[0].emails, ("test@example.invalid",))

    def test_folded_utf8(self):
        b = parse(b"BEGIN:VCARD\nVERSION:3.0\nFN:Long\n name\nEND:VCARD\n")
        self.assertEqual(b.cards[0].name, "Longname")
        self.assertIn(b"\r\n name", b.cards[0].raw)

    def test_legacy_quoted_printable(self):
        b = parse(b"BEGIN:VCARD\r\nVERSION:2.1\r\nFN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=D0=A2=\r\n=D0=B5=D1=81=D1=82\r\nEND:VCARD\r\n")
        self.assertEqual(b.cards[0].name, "Тест")

    def test_version_four_uri_and_group(self):
        b = parse(b"BEGIN:VCARD\nVERSION:4.0\nFN:Example\nitem1.TEL;VALUE=uri:tel:+79000000000\nEND:VCARD\n")
        self.assertEqual(phone_key(b.cards[0].phones[0]), "+79000000000")

    def test_normalization_no_country_guess(self):
        self.assertEqual(phone_key("+7 (900) 000-00-00"), "+79000000000")
        self.assertNotEqual(phone_key("89000000000"), phone_key("+79000000000"))
        self.assertIsNone(phone_key("tel:+79000000000;ext=12"))
        self.assertIsNone(phone_key("123"))

    def test_duplicates_distinguish_different_cards(self):
        book = parse(self.original + self.original + card(name="Другой", tel="+79000000000"))
        self.assertEqual(book.exact_duplicates, (1,))
        self.assertEqual(book.possible_duplicates, ((0, 1, 2),))

    def test_clean_copy_preserves_different_cards(self):
        book = parse(self.original + self.original + card(name="Другой", extra="NOTE:keep\r\n"))
        target = self.root / "clean.vcf"
        result = save(book, target, owner_confirmed=True, remove_exact=True)
        self.assertEqual(result, {"count": 2, "removed": 1})
        self.assertEqual(load(target, owner_confirmed=True).cards, (book.cards[0], book.cards[2]))
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_full_copy(self):
        book = parse(self.original * 2)
        target = self.root / "copy.vcf"
        self.assertEqual(save(book, target, owner_confirmed=True)["count"], 2)
        self.assertEqual(target.read_bytes(), self.original * 2)

    def test_no_overwrite(self):
        book = parse(self.original)
        with self.assertRaises(ContactError):
            save(book, self.source, owner_confirmed=True)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_consent(self):
        with self.assertRaises(ContactError):
            load(self.source)
        with self.assertRaises(ContactError):
            save(parse(self.original), self.root / "copy.vcf")
        self.assertFalse((self.root / "copy.vcf").exists())

    def test_malformed(self):
        for raw in (b"", b"junk", self.original[:-13], b"BEGIN:VCARD\nFN:A\nEND:VCARD\n",
                    b"BEGIN:VCARD\nVERSION:9.0\nEND:VCARD\n", b"\0", self.original+b"junk"):
            with self.subTest(raw=raw), self.assertRaises(ContactError):
                parse(raw)

    def test_symlink(self):
        link = self.root / "link.vcf"
        link.symlink_to(self.source)
        with self.assertRaises(ContactError):
            load(link, owner_confirmed=True)

    def test_session_ios_local_only(self):
        checker = Mock(return_value=Status("ready", "", "", "ios-test"))
        factory = Mock()
        book = ServiceSession(APPLE, "ios-test").run("contacts_load", (str(self.source), True),
                                                     checker=checker, android_factory=factory)
        self.assertEqual(len(book.cards), 1)
        factory.assert_not_called()

    def test_session_wrong_device(self):
        checker = Mock(return_value=Status("ready", "", "", "different"))
        with self.assertRaises(ConnectionLost):
            ServiceSession("Samsung", "old").run("contacts_load", (str(self.source), True), checker=checker)
