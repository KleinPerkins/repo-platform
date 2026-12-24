"""Resolve an inert repo-platform release to the existing Dev preparer."""

from hashlib import sha256
import json
import re

from repo_platform import dev_native_review as dev
from repo_platform.review_evidence_pins import Member, ReleasePin, verify_release


REPOSITORY_ID = 1472074383
PACKAGE = "review-packages/native-v1/"
SCHEMA = "repo-platform-native-review/v1"
MANIFEST = PACKAGE + "manifest.json"
AUDIT = PACKAGE + "upstream-provenance.md"
ARTIFACTS = (
    "docs/runbooks/native-review-package.md",
    PACKAGE + "defaults.json",
    PACKAGE + "enrollment.json",
    PACKAGE + "workflow.json",
    AUDIT,
)
COMPANIONS = ("scripts/delivery_v1/ci.py", "scripts/delivery_v1/review.py", "scripts/reviewer_app.py")


class DistributionSource(dev.GitReleaseSource):
    name = "repo-platform"
    source_id = REPOSITORY_ID
    paths = (MANIFEST, *ARTIFACTS)


class DevCompanions(dev.GitReleaseSource):
    name = "Dev"
    source_id = dev.DEV_REPOSITORY_ID
    paths = COMPANIONS


def _decode_rows(rows, paths):
    if (type(rows) is not list or any(type(row) is not dict
            or set(row) != {"path", "bytes", "sha256"}
            or type(row["bytes"]) is not int or row["bytes"] < 1
            or type(row["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
            for row in rows) or [row["path"] for row in rows] != list(paths)):
        raise ValueError("invalid native review release inventory")
    return {row["path"]: Member("100644", row["bytes"], row["sha256"]) for row in rows}


def resolve(distribution, source, value):
    """Verify closed distribution artifacts and exact Dev companions before selecting the Dev pin."""
    if value == "absent":
        return value
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}:[0-9a-f]{64}", value):
        raise ValueError("select absent or an exact repo-platform COMMIT:MANIFEST_SHA256 pin")
    revision, digest = value.split(":")
    selected = ReleasePin(REPOSITORY_ID, revision, MANIFEST, digest)
    reader = DistributionSource(distribution)

    def decode(_, raw):
        manifest = json.loads(raw, object_pairs_hook=dev.unique)
        if (type(manifest) is not dict or set(manifest) != {"schema", "activation", "dev", "artifacts"}
                or manifest["schema"] != SCHEMA or manifest["activation"] != "inactive"):
            raise ValueError("expected inactive repo-platform native review v1 release")
        return _decode_rows(manifest["artifacts"], ARTIFACTS)

    verify_release(selected, read=reader.read, decode=decode)
    _, raw = reader.read(REPOSITORY_ID, revision, MANIFEST)
    spec = json.loads(raw, object_pairs_hook=dev.unique)["dev"]
    if (type(spec) is not dict or set(spec) != {"repository_id", "pin", "companions"}
            or type(spec["repository_id"]) is not int or spec["repository_id"] != dev.DEV_REPOSITORY_ID
            or type(spec["pin"]) is not str):
        raise ValueError("invalid canonical Dev source selection")
    dev_pin = dev.pin(spec["pin"])
    if dev_pin is None:
        raise ValueError("the release requires an exact Dev pin")
    companions = DevCompanions(source)
    for path, member in _decode_rows(spec["companions"], COMPANIONS).items():
        mode, data = companions.read(dev.DEV_REPOSITORY_ID, dev_pin.revision, path)
        if mode != member.mode or len(data) != member.size or sha256(data).hexdigest() != member.digest:
            raise ValueError(f"canonical Dev companion differs from its release pin: {path}")
    return spec["pin"]


def prepare(distribution, source, destination, base, *, before, after):
    old = resolve(distribution, source, before)
    new = old if after == before else resolve(distribution, source, after)
    return dev.prepare(source, destination, base, before=old, after=new)
