import argparse
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import harness


class CorpusTests(unittest.TestCase):
    def test_pdf_xref_offsets_point_to_objects_and_distinct_inputs_differ(self):
        first = harness.make_pdf("D-one")
        second = harness.make_pdf("D-two")
        self.assertNotEqual(hashlib.sha256(first).digest(), hashlib.sha256(second).digest())
        offset = int(first.split(b"startxref\n", 1)[1].splitlines()[0])
        self.assertEqual(first[offset : offset + 5], b"xref\n")

    def test_generated_identical_corpus_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "I"
            harness.generate(argparse.Namespace(output=str(path), run_id="test", distinct=0, identical=3))
            pdfs = sorted((path / "I").glob("*.pdf"))
            self.assertEqual(len(pdfs), 3)
            self.assertEqual(len({p.read_bytes() for p in pdfs}), 1)

    def test_target_contains_valid_multipart_payload_and_checksum_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "corpus"
            harness.generate(argparse.Namespace(output=str(root), run_id="test", distinct=2, identical=1))
            target_path = Path(temp) / "targets.jsonl"
            checksums = harness.create_targets(root, "D", "http://127.0.0.1:18080", target_path, 1)
            rows = [json.loads(line) for line in target_path.read_text().splitlines()]
            self.assertEqual(len(rows), 1)
            body = base64.b64decode(rows[0]["body"])
            self.assertIn(b"Content-Disposition: form-data; name=\"file\"", body)
            self.assertIn(b"%PDF-1.4", body)
            self.assertEqual(checksums, [json.loads((root / "manifest.json").read_text())[0]["sha256"]])

    def test_percentiles_interpolate_and_empty_is_unavailable(self):
        self.assertEqual(harness.percentile([0.0, 10.0], 0.5), 5.0)
        self.assertIsNone(harness.percentile([], 0.5))

    def test_receipt_uses_vegeta_top_level_body(self):
        body = base64.b64encode(
            b'{"document_id":"doc-1","status":"pending","status_url":"/documents/doc-1"}'
        ).decode("ascii")
        receipt = harness.read_receipt({"body": body})
        self.assertEqual(receipt["document_id"], "doc-1")

    def test_docker_memory_units_are_converted_to_bytes(self):
        self.assertEqual(harness.parse_bytes("100MiB"), 100 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
