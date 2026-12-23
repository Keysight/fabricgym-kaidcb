"""Rewrite the golden request files from the current code.

Only run this when a golden diff has been reviewed and accepted. A red
golden is never fixed by regenerating it: read the diff first, because a vendor
change to a default is a decision to record, not a test to turn green.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tests.test_examples import GOLDEN_DIR, PARAMS_EXAMPLES, assemble_example  # noqa: E402
from tests.test_golden_request import (  # noqa: E402
    GOLDEN_PATH,
    INFRA_GOLDEN_PATH,
    build_all_defaults_infrastructure,
    build_all_defaults_request,
)


def regen_example_goldens() -> None:
    """Rewrite tests/golden/examples/<stem>.json for every examples/params_*.py."""
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    for example in PARAMS_EXAMPLES:
        out = GOLDEN_DIR / f"{example.stem}.json"
        out.write_text(assemble_example(example))
        print("wrote", out, out.stat().st_size, "bytes")


def main() -> None:
    GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN_PATH.write_text(build_all_defaults_request())
    INFRA_GOLDEN_PATH.write_text(asyncio.run(build_all_defaults_infrastructure()))
    for path in (GOLDEN_PATH, INFRA_GOLDEN_PATH):
        print("wrote", path, path.stat().st_size, "bytes")
    regen_example_goldens()


if __name__ == "__main__":
    main()
