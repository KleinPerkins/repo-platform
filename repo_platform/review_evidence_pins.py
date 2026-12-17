"""Prepare inert review source in Git without selecting or enrolling a review route."""

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from tempfile import TemporaryDirectory
from typing import Mapping


MODES = {"100644", "100755"}
OBJECT_ID_LENGTH = {b"sha1": 40, b"sha256": 64}


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _path(path):
    if (not _matches(r"[A-Za-z0-9._/-]+", path)
            or any(part.lower() in ("", ".", "..", ".git") for part in path.split("/"))):
        raise ValueError("invalid managed source path")
    return path


@dataclass(frozen=True)
class Member:
    mode: str
    size: int
    digest: str


@dataclass(frozen=True)
class ReleasePin:
    source_id: int
    revision: str
    manifest_path: str
    manifest_digest: str


def verify_release(pin, *, read, decode):
    """Authenticate a complete release using the owner's exact-object reader and decoder.

    The reader must bind the immutable repository ID, commit and path, and return
    the Git mode and blob bytes. The decoder must validate the owner's manifest
    schema, compatibility and complete member inventory, not just selected rows.
    """
    if (not isinstance(pin, ReleasePin) or type(pin.source_id) is not int or pin.source_id <= 0
            or not _matches(r"[0-9a-f]{40}", pin.revision)
            or not _matches(r"[0-9a-f]{64}", pin.manifest_digest)):
        raise ValueError("invalid immutable release pin")
    mode, data = read(pin.source_id, pin.revision, _path(pin.manifest_path))
    if mode != "100644" or type(data) is not bytes or sha256(data).hexdigest() != pin.manifest_digest:
        raise ValueError("review release manifest differs from its pin")
    members: Mapping[str, Member] = decode(pin, data)
    if not members or pin.manifest_path in members:
        raise ValueError("review release requires a closed member inventory")
    files = {}
    for path, member in sorted(members.items()):
        _path(path)
        if (not isinstance(member, Member) or member.mode not in MODES or type(member.size) is not int
                or member.size < 0 or not _matches(r"[0-9a-f]{64}", member.digest)):
            raise ValueError("invalid review release member pin")
        mode, data = read(pin.source_id, pin.revision, path)
        if (mode != member.mode or type(data) is not bytes or len(data) != member.size
                or sha256(data).hexdigest() != member.digest):
            raise ValueError(f"review release member differs from its pin: {path}")
        files[path] = (mode, data)
    return files


def prepare_tree(repository, base, *, managed, before, after, read, decode):
    """Prepare and return a Git tree ID without changing a checkout, index or ref.

    ``managed`` is the owner's exact path allowlist, not inferred from a release.
    ``None`` means the affected paths are explicitly absent. For recovery, supply
    the current and prior pins in that order (prior may be absent).
    This never chooses a predecessor or decides whether it is compatible.
    """
    if not _matches(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", base):
        raise ValueError("an exact destination commit is required")
    permitted = {_path(path) for path in managed}
    original = {} if before is None else verify_release(before, read=read, decode=decode)
    proposed = original if before == after else (
        {} if after is None else verify_release(after, read=read, decode=decode))
    paths = original.keys() | proposed.keys()
    if not paths or not paths <= permitted:
        raise ValueError("review release includes a path outside the owner's managed set")
    if before is not None and after is not None and before.source_id != after.source_id:
        raise ValueError("review release source identity changed")
    repository = Path(repository).resolve(strict=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)

    def git(*argv, data=None, directory=repository, environment=env):
        result = subprocess.run(
            ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
             "-C", str(directory), *argv], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=environment, check=False,
        )
        if result.returncode:
            raise ValueError(f"could not prepare review source tree ({argv[0]})")
        return result.stdout

    if git("rev-parse", "--show-toplevel").rstrip(b"\n") != os.fsencode(repository):
        raise ValueError("destination must be the exact worktree root")
    object_format = git("rev-parse", "--show-object-format=storage").strip()
    if len(base) != OBJECT_ID_LENGTH.get(object_format):
        raise ValueError("an exact destination commit is required for its Git object format")
    try:
        base_type = git("cat-file", "-t", base)
    except ValueError as exc:
        raise ValueError("destination base commit does not exist") from exc
    if base_type != b"commit\n":
        raise ValueError("destination base is not a commit")
    if git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip() != base.encode("ascii"):
        raise ValueError("destination base does not identify the exact commit")
    tree = git("rev-parse", f"{base}^{{tree}}").strip().decode("ascii")
    entries = {}
    for row in git("ls-tree", "-rtz", "--full-tree", tree).split(b"\0"):
        if row:
            info, name = row.split(b"\t", 1)
            mode, _, oid = info.split()
            entries[name] = (mode, oid)
    spellings = {}
    for name in entries:
        spellings.setdefault(name.lower(), set()).add(name)

    def register(name):
        aliases = spellings.setdefault(name.lower(), set())
        if aliases - {name}:
            raise ValueError("managed source path conflicts on a case-insensitive checkout")
        aliases.add(name)

    for path in sorted(paths):
        name = path.encode("ascii")
        register(name)
        for parent in PurePosixPath(path).parents:
            if parent == PurePosixPath("."):
                continue
            key = parent.as_posix().encode("ascii")
            register(key)
            entry = entries.get(key)
            if ((entry is not None and entry[0] != b"040000")
                    or parent.as_posix() in paths):
                raise ValueError(f"managed source path conflicts with an existing path: {path}")
        entry = entries.get(name)
        expected = original.get(path)
        if (expected is None and entry is not None) or (expected is not None and (
                entry is None or entry[0] != expected[0].encode("ascii")
                or git("cat-file", "blob", entry[1].decode("ascii")) != expected[1])):
            raise ValueError(f"managed source preimage changed: {path}")
    if original == proposed:
        return tree

    objects = os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-path", "objects").removesuffix(b"\n"))
    with TemporaryDirectory(prefix="repo-platform-review-") as temp:
        scratch = Path(temp).resolve()
        git("init", "--quiet", "--bare", "--template=", f"--object-format={object_format.decode('ascii')}",
            directory=scratch)
        # Share only the destination object store, not its configuration, hooks, index or refs.
        scratch_env = dict(env, GIT_OBJECT_DIRECTORY=objects, GIT_INDEX_FILE=str(scratch / "index"))

        def prepare(*argv, data=None):
            return git(*argv, data=data, directory=scratch, environment=scratch_env)

        prepare("read-tree", tree)
        updates = []
        for path in sorted(paths):
            if original.get(path) == proposed.get(path):
                continue
            if path in proposed:
                mode, payload = proposed[path]
                oid = prepare("hash-object", "-w", "--stdin", data=payload).strip()
            else:
                mode, oid = "0", b"0" * len(tree)
            updates.append(mode.encode("ascii") + b" " + oid + b"\t" + path.encode("ascii") + b"\0")
        prepare("update-index", "-z", "--index-info", data=b"".join(updates))
        return prepare("write-tree").strip().decode("ascii")
