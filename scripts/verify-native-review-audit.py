"""Compare the inert audit copy with authenticated, independently obtained Dev Git objects."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_platform.native_review_audit import verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev-source", type=Path, required=True)
    parser.add_argument("--distribution-source", type=Path, required=True)
    parser.add_argument("--release", required=True, help="exact repo-platform COMMIT:MANIFEST_SHA256")
    args = parser.parse_args()
    try:
        verify(args.distribution_source, args.dev_source, args.release)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Review audit refused: {error}\n")
    print("Exact Dev audit copy verified")


if __name__ == "__main__":
    main()
