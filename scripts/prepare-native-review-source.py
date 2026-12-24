"""Prepare an inert Dev review source tree for normal source review."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_platform.dev_native_review import prepare
from repo_platform.native_review_release import prepare as prepare_release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev-source", type=Path, required=True,
                        help="local Git source independently fetched from KleinPerkins/dev")
    parser.add_argument("--distribution-source", type=Path,
                        help="independently fetched KleinPerkins/repo-platform release Git objects")
    parser.add_argument("--destination", type=Path, required=True, help="exact destination worktree root")
    parser.add_argument("--base", required=True, help="exact destination base commit")
    parser.add_argument("--before", required=True,
                        help="absent or exact COMMIT:MANIFEST_SHA256 from the selected source")
    parser.add_argument("--after", required=True,
                        help="absent or exact COMMIT:MANIFEST_SHA256 from the selected source")
    args = parser.parse_args()
    try:
        if args.distribution_source is None:
            tree = prepare(args.dev_source, args.destination, args.base, before=args.before, after=args.after)
        else:
            tree = prepare_release(args.distribution_source, args.dev_source, args.destination, args.base,
                                   before=args.before, after=args.after)
        print(tree)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Review source preparation refused: {error}\n")


if __name__ == "__main__":
    main()
