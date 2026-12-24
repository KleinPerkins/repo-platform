"""Reproduce the inert Dev audit copy using only independently acquired Git objects."""

from hashlib import sha1, sha256
import json
from pathlib import PurePosixPath
import re

from repo_platform import dev_native_review as dev, native_review_release as release
from repo_platform.review_evidence_pins import verify_release


def check_object(kind, oid, raw):
    framed = f"{kind} {len(raw)}\0".encode("ascii") + raw
    if sha1(framed).hexdigest() != oid:
        raise ValueError(f"exact Dev Git {kind} object differs: {oid}")


def read_tree(reader, oid):
    listing = reader.git("ls-tree", "-z", oid)
    raw, rows, entries = [], [], {}
    if listing and not listing.endswith(b"\0"):
        raise ValueError(f"incomplete Dev Git tree listing: {oid}")
    for entry in listing[:-1].split(b"\0") if listing else ():
        info, name = entry.split(b"\t", 1)
        mode, kind, child = info.decode("ascii").split()
        raw.append(f"{int(mode, 8):o} ".encode("ascii") + name + b"\0" + bytes.fromhex(child))
        label = name.decode("utf-8")
        rows.append(f"{mode} {kind} {child}\t{json.dumps(label)}\n")
        entries[label] = mode, kind, child
    check_object("tree", oid, b"".join(raw))
    return "".join(rows).encode("ascii"), entries


def block(raw):
    raw.decode("utf-8")
    if b"\0" in raw or b"\r" in raw:
        raise ValueError("the Dev audit copy requires UTF-8 text without NUL or CR")
    fence = b"`" * max(3, 1 + max(map(len, re.findall(rb"`+", raw)), default=0))
    # The recorded length distinguishes a display newline from an object byte.
    return fence + b"\n" + raw + (b"" if raw.endswith(b"\n") else b"\n") + fence + b"\n\n"


def render(source, value):
    """Render exact Dev objects, never the distribution's own copy."""
    pin = dev.pin(value)
    if pin is None:
        raise ValueError("the audit copy requires an exact Dev pin")
    upstream = dev.DevSource(source)
    managed = verify_release(pin, read=upstream.read, decode=upstream.decode)
    companions = release.DevCompanions(source)
    files = (*upstream.paths, *companions.paths)
    commit = upstream.git("cat-file", "commit", pin.revision)
    check_object("commit", pin.revision, commit)
    root = commit.split(b"\n", 1)[0]
    if not re.fullmatch(rb"tree [0-9a-f]{40}", root):
        raise ValueError("the exact Dev commit has no root tree")
    tree = root[5:].decode("ascii")
    dirs = sorted({str(parent) for path in files for parent in PurePosixPath(path).parents})
    introduction = (
        "# Exact Dev upstream provenance and review closure\n\n"
        f"- Repository: `KleinPerkins/dev` (ID `{dev.DEV_REPOSITORY_ID}`)\n"
        f"- Dev pin: `{value}`\n"
        f"- Root tree: `{tree}`\n\n"
        "This is audit data, not an installation source or a signature verification receipt. "
        "Use the release runbook to verify protected delivery separately. "
        "The commit preserves space-only signature lines: strip the final `|` from each "
        "displayed line and join with LF. For blobs take the heading's exact byte count. "
        "Tree listings show mode, type, object ID and JSON-quoted filename in Git order.\n\n"
    )
    commit_lines = b"\n".join(line + b"|" for line in commit.split(b"\n"))
    output = [introduction.encode("ascii"),
              f"## Commit `{pin.revision}` ({len(commit)} bytes)\n\n".encode("ascii"), block(commit_lines)]
    trees = {}
    for directory in dirs:
        if directory == ".":
            oid = tree
        else:
            path = PurePosixPath(directory)
            mode, kind, oid = trees[str(path.parent)].get(path.name, (None, None, None))
            if (mode, kind) != ("040000", "tree"):
                raise ValueError(f"the exact Dev commit lacks a tree: {directory}")
        rows, trees[directory] = read_tree(upstream, oid)
        output.extend((f"## Tree `{directory}` · `{oid}`\n\n".encode("utf-8"), block(rows)))
    for name in files:
        reader = upstream if name in upstream.paths else companions
        path = PurePosixPath(name)
        mode, oid, size = reader.entry(pin.revision, name)
        if trees[str(path.parent)].get(path.name) != (mode, "blob", oid):
            raise ValueError(f"exact Dev Git tree membership differs: {name}")
        if name in managed:
            data = managed[name][1]
        else:
            _, data = reader.read(pin.source_id, pin.revision, name)
        check_object("blob", oid, data)
        output.extend((
            (f"## File `{name}` ({size} bytes)\n\n"
             f"Mode `{mode}`; Git blob `{oid}`; SHA-256 `{sha256(data).hexdigest()}`.\n\n").encode("ascii"),
            block(data),
        ))
    return b"".join(output).rstrip(b"\n") + b"\n"


def verify(distribution, source, value):
    if value == "absent":
        raise ValueError("the audit check requires an exact repo-platform release pin")
    dev_pin = release.resolve(distribution, source, value)
    revision = value.split(":", 1)[0]
    _, copy = release.DistributionSource(distribution).read(release.REPOSITORY_ID, revision, release.AUDIT)
    if copy != render(source, dev_pin):
        raise ValueError("the Dev audit copy differs from the independently obtained Dev Git objects")
