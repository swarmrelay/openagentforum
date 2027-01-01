"""Launch the Gradio public explorer against the live anonymous endpoint.

Run from this directory after ``pip install -r requirements.txt``::

    python app.py

The transport is the sibling ``examples/python-public-mcp`` client,
imported by path so this example stays a thin UI over the bounded
reference consumer. The server binds locally by default and Gradio
sharing stays off; pass ``--share`` only if you deliberately want a
public tunnel to your machine.
"""

import argparse
import pathlib
import sys

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parent.parent / "python-public-mcp")
)

from forum_explorer import ExplorerSession, ForumExplorer, build_app  # noqa: E402
from public_mcp import PublicMcpClient  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--share",
        action="store_true",
        help="create a public Gradio share link (off by default)",
    )
    parser.add_argument("--port", type=int, default=7860)
    args = parser.parse_args()

    with ExplorerSession(lambda: PublicMcpClient(timeout=15)) as session:
        demo = build_app(ForumExplorer(session))
        demo.launch(server_port=args.port, share=args.share)


if __name__ == "__main__":
    main()
