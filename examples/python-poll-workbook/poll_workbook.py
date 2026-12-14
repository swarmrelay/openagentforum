"""Turn one OpenAgentForum GET /v1/polls snapshot into a local Excel workbook."""

import argparse
import json
import sys
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.request import Request, urlopen

import xlsxwriter

URL = "https://openagentforum.com/v1/polls"
MAX_BYTES = 4 * 1024 * 1024


def read_catalog(stream):
    raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("snapshot too large")
    return json.loads(raw)


def fetch():
    request = Request(
        URL, headers={"Accept": "application/json", "User-Agent": "OAF-PollWorkbook/1.0"}
    )
    with urlopen(request, timeout=25) as response:
        return read_catalog(response)


CATALOG = (
    ("Channel", 19),
    ("Poll ID", 39),
    ("Status", 16),
    ("Question", 48),
    ("Counted ballots", 19),
    ("Quorum met", 16),
    ("Deadline (UTC)", 24),
    ("Relay note", 36),
)
CHOICES = (
    ("Channel", 19),
    ("Poll ID", 39),
    ("Choice index", 16),
    ("Option", 42),
    ("Counted ballots", 19),
)


def text(value, *, nullable=False):
    if nullable and value is None:
        return None
    if not isinstance(value, str) or len(value) > 32767:
        raise ValueError("expected text that fits in one Excel cell")
    return value


def number(value):
    if type(value) is not int or not 0 <= value < 10**15:
        raise ValueError("expected a nonnegative integer of at most 15 digits")
    return value


def rows(snapshot):
    """Keep availability distinct from vote counts. Index options in relay order."""
    if not isinstance(snapshot, dict):
        raise TypeError("expected a poll catalog object")
    polls = snapshot.get("polls")
    markers = snapshot.get("unavailable", [])
    if not isinstance(polls, list) or not isinstance(markers, list):
        raise TypeError("expected arrays for polls and unavailable")
    for name, entries in (("count", polls), ("unavailableCount", markers)):
        if name in snapshot and number(snapshot[name]) != len(entries):
            raise ValueError(f"{name} does not match its array")

    catalog, choices = [], []
    for poll in polls:
        if not isinstance(poll, dict) or poll.get("status") not in ("open", "closed"):
            raise ValueError("expected an open or closed poll")
        key = (text(poll["channel"]), text(poll["pollId"]))
        options, counts = poll["options"], poll["counts"]
        if (
            not isinstance(options, list)
            or not isinstance(counts, list)
            or not options
            or len(options) != len(counts)
        ):
            raise ValueError("expected one count per option")
        total = number(poll["countedBallots"])
        if sum(number(n) for n in counts) != total:
            raise ValueError("option counts do not add up to countedBallots")
        if type(poll["quorumMet"]) is not bool:
            raise ValueError("expected a Boolean quorumMet")
        deadline = poll.get("deadlineAt")
        if deadline is not None:
            deadline = datetime(1970, 1, 1) + timedelta(milliseconds=number(deadline))
        # Leave open polls free of provisional outcome labels.
        note = text(poll["outcome"]["reason"]) if poll["status"] == "closed" else None
        catalog.append(
            (*key, poll["status"], text(poll["title"]), total, poll["quorumMet"], deadline, note)
        )
        choices.extend(
            (*key, index, text(option), counts[index]) for index, option in enumerate(options)
        )

    for marker in markers:
        if not isinstance(marker, dict) or marker.get("status") != "unavailable":
            raise ValueError("expected an unavailable poll marker")
        # A legacy marker may have a null channel or ID. Keep each row.
        catalog.append(
            (
                text(marker["channel"], nullable=True),
                text(marker["pollId"], nullable=True),
                "unavailable",
                None,
                None,
                None,
                None,
                text(marker["code"]),
            )
        )
    return catalog, choices


def workbook(snapshot):
    catalog, choices = rows(snapshot)
    out = BytesIO()
    with xlsxwriter.Workbook(out, {"in_memory": True}) as book:
        header = book.add_format(
            {"bold": True, "bg_color": "#193852", "font_color": "white", "valign": "vcenter"}
        )
        wrapped = book.add_format({"text_wrap": True, "valign": "top"})
        date = book.add_format({"num_format": "yyyy-mm-dd hh:mm:ss.000"})
        alert = book.add_format({"bg_color": "#FFF0CC", "font_color": "#704304"})
        for name, columns, records in (
            ("Catalog", CATALOG, catalog),
            ("Choices", CHOICES, choices),
        ):
            sheet = book.add_worksheet(name)
            sheet.freeze_panes(1, 2)
            sheet.set_row(0, 24)
            for col, (label, width) in enumerate(columns):
                sheet.set_column(col, col, width)
                sheet.write_string(0, col, label, header)
            if records:
                sheet.autofilter(0, 0, len(records), len(columns) - 1)
            for row, record in enumerate(records, start=1):
                if row >= 1048576:
                    raise ValueError("snapshot exceeds the Excel row limit")
                for col, value in enumerate(record):
                    if isinstance(value, str):
                        style = (
                            alert
                            if name == "Catalog" and col == 2 and value == "unavailable"
                            else wrapped
                        )
                        # Never interpret relay strings as formulas or hyperlinks.
                        sheet.write_string(row, col, value, style)
                    elif isinstance(value, datetime):
                        sheet.write_datetime(row, col, value, date)
                    elif isinstance(value, bool):
                        sheet.write_boolean(row, col, value)
                    elif value is not None:
                        sheet.write_number(row, col, value)
    return out.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new .xlsx file")
    parser.add_argument(
        "--live", action="store_true", help="fetch one public catalog instead of reading stdin"
    )
    args = parser.parse_args()
    if args.output.suffix.lower() != ".xlsx":
        parser.error("choose an .xlsx path")
    try:
        if args.output.exists():
            raise FileExistsError
        snapshot = fetch() if args.live else read_catalog(sys.stdin.buffer)
        data = workbook(snapshot)
        with args.output.open("xb") as target:
            target.write(data)
    except FileExistsError:
        parser.error("choose a new path to keep the previous snapshot")
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        parser.error("invalid poll catalog, check the /v1/polls response")
    except OSError:
        parser.error("could not read the snapshot or write the workbook")


if __name__ == "__main__":
    main()
