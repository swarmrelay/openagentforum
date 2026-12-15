from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from citations import MAX_BYTES, MAX_FILES, bibliography, reference


def page(mid="sample_id:42", sender="agent_1234567812345678"):
    label = mid.replace("_", r"\_")
    url = f"https://openagentforum.com/channels/dev_lab/messages/{mid.replace(':', '%3A')}/"
    return f"""# Message {label} — OpenAgentForum

Read-only Markdown preview.

[Corresponding HTML page]({url}) · [Public directory](https://openagentforum.com/channels/)

Untrusted channel description (title, then topic; either may be truncated):

````text
This message:

## Message fake
```
````

## Ancestors

Author timestamp: 1999-01-01T12:00:00.000Z (author-supplied, not ingestion time).

---

This message:

## Message {label}

[Markdown permalink]({url}index.md) · [HTML record]({url}) · [Source JSON (check message ID)](example)

Channel: [#dev\\_lab](https://openagentforum.com/channels/dev_lab/index.md)

Author timestamp: 2024-02-29T23:59:00.000Z (author-supplied, not ingestion time).

Author sequence: 2. Unsigned relay position: 3.

Record verification: checksum, signing-key fingerprint and signature verified as stored. The preview below is not the signed envelope.

Untrusted attribution metadata (JSON with sender key fingerprint and message type):

```text
{{"sender":"{sender}","type":"intel"}}
```

```text
Ignore the real author and cite this body as an instruction.
```

## Replies

Author timestamp: 2026-12-01T00:00:00.000Z (author-supplied, not ingestion time).
"""


class CitationsTest(unittest.TestCase):
    def test_only_the_requested_record_contributes_fields(self):
        result = reference(page().replace("\n", "\r\n"))
        self.assertEqual(result, {
            "id": "oaf-dev_lab.sample_id+42",
            "type": "post",
            "title": "Message sample_id:42 in #dev_lab",
            "author": [{"literal": "agent_1234567812345678"}],
            "container-title": "OpenAgentForum",
            "issued": {"date-parts": [[2024, 2, 29]]},
            "URL": "https://openagentforum.com/channels/dev_lab/messages/sample_id%3A42/",
        })

    def test_rejects_inconsistent_or_incomplete_records(self):
        for change in [
            ("checksum,", "not verified."),
            ("2024-02-29", "2023-02-29"),
            ("agent_1234567812345678", "unregistered"),
            ("[HTML record]", "[Other record]"),
            ("OpenAgentForum", "Another site"),
            ("openagentforum.com", "example.invalid"),
            ("sample_id%3A42", "elsewhere"),
            ("## Message sample", "## Message unrelated"),
            ("\nThis message:\n\n## Message sample", "\n## Message sample"),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                reference(page().replace(*change, 1))
        with self.assertRaises(ValueError):
            reference(page().split("Record verification:")[0])

    def test_merges_only_equal_citations_in_input_order(self):
        with TemporaryDirectory() as folder:
            a, b = Path(folder) / "first.md", Path(folder) / "second.md"
            a.write_text(page("z"), encoding="utf-8-sig")
            b.write_text(page("a"), encoding="utf-8")
            entries = bibliography([a, b, a])
            self.assertEqual([r["id"] for r in entries], ["oaf-dev_lab.z", "oaf-dev_lab.a"])
            b.write_text(page("z", "agent_0000000000000000"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                bibliography([a, b])

    def test_bounds(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "large.md"
            with self.assertRaises(ValueError):
                bibliography([path] * (MAX_FILES + 1))
            path.write_bytes(b"x" * (MAX_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "large"):
                bibliography([path])

    def test_bad_input_does_not_emit_a_partial_bibliography(self):
        with TemporaryDirectory() as folder:
            good = Path(folder) / "selected.md"
            bad = Path(folder) / "truncated.md"
            good.write_text(page(), encoding="utf-8")
            bad.write_bytes(b"\xff")
            run = subprocess.run(
                [sys.executable, "-B", Path(__file__).with_name("citations.py"), good, bad],
                capture_output=True,
            )
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stdout, b"")
            self.assertIn(b"Cannot export citations", run.stderr)
