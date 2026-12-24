"""Consume the inactive Dev native-review package from approved local Git objects."""

import json
import os
from pathlib import Path
import re
import subprocess

from repo_platform.review_evidence_pins import Member, ReleasePin, prepare_tree


DEV_REPOSITORY_ID = 1459458379
DEV_COMMIT_ID = r"[0-9a-f]{40}"
MANIFEST = ".github/native-review-manifest.json"
# Only these repository-owned paths may be materialized. The source manifest
# must match this inventory; it cannot add a destination or remap a path.
MANAGED_PATHS = (
    ".github/native-review.md",
    "scripts/native_review_diff.py",
    "scripts/native_review_material.py",
    "scripts/native_review_publication.py",
    "scripts/native_review_readback.py",
    "scripts/native_review_scope.py",
    "scripts/review_evidence.py",
)


def pin(value):
    if value == "absent":
        return None
    if not re.fullmatch(rf"{DEV_COMMIT_ID}:[0-9a-f]{{64}}", value):
        raise ValueError("select absent or an exact Dev SHA-1 COMMIT:MANIFEST_SHA256 pin")
    revision, digest = value.split(":")
    return ReleasePin(DEV_REPOSITORY_ID, revision, MANIFEST, digest)


def unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate field in Dev native-review manifest")
        out[key] = value
    return out


class GitReleaseSource:
    """Read a closed set of blobs from independently obtained SHA-1 Git objects."""

    def __init__(self, repository):
        self.repository = Path(repository).resolve(strict=True)
        if self.git("rev-parse", "--show-prefix") != b"\n":
            raise ValueError(f"{self.name} source must be an exact Git repository root")
        if self.git("rev-parse", "--show-object-format=storage") != b"sha1\n":
            raise ValueError(f"the {self.name} v1 package requires a SHA-1 source repository")
        self.entries = {}

    def git(self, *argv):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        result = subprocess.run(
            ["git", "--no-optional-locks", "--no-replace-objects", "--no-lazy-fetch",
             "-C", str(self.repository), *argv], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, check=False,
        )
        if result.returncode:
            raise ValueError(f"could not read exact {self.name} Git objects ({argv[0]})")
        return result.stdout

    def entry(self, revision, path):
        if not isinstance(revision, str) or not re.fullmatch(DEV_COMMIT_ID, revision):
            raise ValueError(f"an exact {self.name} SHA-1 commit ID is required")
        if revision not in self.entries:
            if self.git("cat-file", "-t", revision) != b"commit\n":
                raise ValueError(f"the {self.name} package pin is not a commit")
            resolved = self.git("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").strip()
            if resolved != revision.encode("ascii"):
                raise ValueError(f"the {self.name} package pin does not identify the exact commit")
            rows = self.git("ls-tree", "-lz", "--full-tree", revision, "--", *self.paths)
            entries = {}
            for row in rows.rstrip(b"\0").split(b"\0") if rows else ():
                info, name = row.split(b"\t", 1)
                mode, kind, oid, size = info.split()
                if (mode, kind) != (b"100644", b"blob"):
                    raise ValueError(f"the {self.name} package members must be regular Git blobs")
                entries[name.decode("ascii")] = mode.decode("ascii"), oid.decode("ascii"), int(size)
            self.entries[revision] = entries
        try:
            return self.entries[revision][path]
        except KeyError:
            raise ValueError(f"the {self.name} commit is missing an exact file: {path}") from None

    def read(self, source_id, revision, path):
        if source_id != self.source_id or path not in self.paths:
            raise ValueError(f"unexpected {self.name} native-review source identity or path")
        mode, oid, size = self.entry(revision, path)
        data = self.git("cat-file", "blob", oid)
        if len(data) != size:
            raise ValueError(f"the {self.name} Git blob does not match its recorded size: {path}")
        return mode, data


class DevSource(GitReleaseSource):
    name = "Dev"
    source_id = DEV_REPOSITORY_ID
    paths = (MANIFEST, *MANAGED_PATHS)

    def decode(self, release, data):
        receipt = json.loads(data, object_pairs_hook=unique)
        if (not isinstance(receipt, dict) or set(receipt) != {"schema", "activation", "files"}
                or receipt["schema"] != "dev-native-review-package/v1" or receipt["activation"] != "inactive"
                or not isinstance(receipt["files"], list)):
            raise ValueError("an inactive Dev native-review v1 manifest is required")
        rows = receipt["files"]
        if (any(not isinstance(row, dict) or set(row) != {"path", "sha256"}
                or not isinstance(row["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
                for row in rows)
                or [row["path"] for row in rows] != list(MANAGED_PATHS)):
            raise ValueError("Dev native-review package inventory changed")
        members = {}
        for row in rows:
            path = row["path"]
            mode, _, size = self.entry(release.revision, path)
            members[path] = Member(mode, size, row["sha256"])
        return members


def prepare(source, destination, base, *, before, after):
    """Prepare source only; callers select pins, not managed paths."""
    dev = DevSource(source)
    return prepare_tree(destination, base, managed=MANAGED_PATHS, before=pin(before), after=pin(after),
                        read=dev.read, decode=dev.decode)
