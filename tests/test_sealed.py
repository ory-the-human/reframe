"""The chunked AES-GCM files backups are made of. Run: python -m unittest"""

import io
import json
import struct
import unittest
from unittest import mock

from reframe import sealed

KEY = sealed.Keys.from_text(sealed.new_key())


def seal(data: bytes, keys=KEY, header=None) -> bytes:
    out = io.BytesIO()
    sealed.seal(io.BytesIO(data), out, keys, header)
    return out.getvalue()


def unseal(blob: bytes, keys=KEY) -> bytes:
    out = io.BytesIO()
    sealed.unseal(io.BytesIO(blob), out, keys)
    return out.getvalue()


def prefix_len(blob: bytes) -> int:
    (n,) = struct.unpack(">I", blob[5:9])
    return 9 + n + sealed.SALT


def chunks(blob: bytes) -> tuple[bytes, list[bytes]]:
    p, size = prefix_len(blob), sealed.CHUNK + sealed.TAG
    return blob[:p], [blob[i:i + size] for i in range(p, len(blob), size)]


class SealedTest(unittest.TestCase):
    def test_round_trips_at_chunk_boundaries(self):
        for n in (0, 1, sealed.CHUNK - 1, sealed.CHUNK, sealed.CHUNK + 1, 2 * sealed.CHUNK):
            data = bytes(i % 251 for i in range(n))
            self.assertEqual(unseal(seal(data)), data, n)

    def test_an_empty_file_is_one_empty_last_chunk(self):
        blob = seal(b"")
        self.assertEqual(len(blob), prefix_len(blob) + sealed.TAG)
        self.assertEqual(unseal(blob), b"")

    def test_an_exact_multiple_of_the_chunk_size_has_no_extra_chunk(self):
        data = b"x" * (2 * sealed.CHUNK)
        blob = seal(data)
        self.assertEqual(len(blob), prefix_len(blob) + 2 * (sealed.CHUNK + sealed.TAG))
        self.assertEqual(unseal(blob), data)
        # Dropping the last (full) chunk leaves a file whose new last chunk wasn't sealed as last.
        with self.assertRaises(sealed.Damaged):
            unseal(blob[:-(sealed.CHUNK + sealed.TAG)])

    @mock.patch.object(sealed, "CHUNK", 16)
    def test_tampering_is_detected(self):
        data = bytes(range(56))  # three full chunks and a partial one
        blob = seal(data, header={"note": "aaaa"})
        prefix, parts = chunks(blob)
        self.assertEqual([len(c) for c in parts], [32, 32, 32, 24])
        self.assertEqual(unseal(blob), data)

        cases = {
            "header": blob.replace(b'"note": "aaaa"', b'"note": "aaab"'),
            "chunk": prefix + parts[0] + bytes([parts[1][0] ^ 1]) + parts[1][1:] + parts[2] + parts[3],
            "tag": blob[:-1] + bytes([blob[-1] ^ 1]),
            "truncated": prefix + b"".join(parts[:3]),
            "cut mid-chunk": blob[:-5],
            "cut inside the tag": prefix + b"".join(parts[:3]) + parts[3][:10],
            "reordered": prefix + parts[1] + parts[0] + parts[2] + parts[3],
            "chunk dropped": prefix + parts[0] + parts[2] + parts[3],
            "salt": prefix[:-1] + bytes([prefix[-1] ^ 1]) + b"".join(parts),
        }
        for name, bad in cases.items():
            with self.subTest(name), self.assertRaises(sealed.Damaged):
                unseal(bad)

    def test_a_wrong_key_says_it_doesnt_fit(self):
        blob = seal(b"photo")
        with self.assertRaisesRegex(sealed.WrongKey, "doesn't fit"):
            unseal(blob, sealed.Keys.from_text(sealed.new_key()))

    def test_a_forged_key_id_still_fails_to_decrypt(self):
        other = sealed.Keys.from_text(sealed.new_key())
        blob = seal(b"photo")
        head = json.loads(blob[9:prefix_len(blob) - sealed.SALT])
        forged = json.dumps({**head, "key_id": other.key_id}, sort_keys=True).encode()
        self.assertEqual(len(forged), len(blob[9:prefix_len(blob) - sealed.SALT]))
        with self.assertRaises(sealed.Damaged):
            unseal(blob[:9] + forged + blob[prefix_len(blob) - sealed.SALT:], other)

    def test_other_files_are_not_backups(self):
        for data in (b"", b"PK\x03\x04 a zip", sealed.MAGIC + b"\x09" + b"\0" * 30):
            with self.subTest(data), self.assertRaises(sealed.Damaged):
                sealed.read_header(io.BytesIO(data))

    def test_header_is_readable_without_the_key(self):
        blob = seal(b"x", header={"id": "20261201T030000Z"})
        self.assertEqual(sealed.read_header(io.BytesIO(blob)), {"id": "20261201T030000Z", "key_id": KEY.key_id})

    def test_key_text(self):
        text = sealed.new_key()
        self.assertRegex(text, r"^([A-Z2-7]{4}-){7}[A-Z2-7]{4}$")
        raw = sealed.parse_key(text)
        self.assertEqual(sealed.parse_key(" " + text.lower().replace("-", " ") + "\n"), raw)
        self.assertEqual(sealed.parse_key(text.replace("-", "")), raw)
        for bad in ("", "not a key", text[:-4]):
            with self.subTest(bad), self.assertRaises(sealed.WrongKey):
                sealed.parse_key(bad)

    def test_blob_ids_depend_on_the_key(self):
        other = sealed.Keys.from_text(sealed.new_key())
        self.assertEqual(KEY.blob_id(io.BytesIO(b"a")), KEY.blob_id(io.BytesIO(b"a")))
        self.assertNotEqual(KEY.blob_id(io.BytesIO(b"a")), other.blob_id(io.BytesIO(b"a")))


if __name__ == "__main__":
    unittest.main()
