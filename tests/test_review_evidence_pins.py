from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

from repo_platform.review_evidence_pins import Member, ReleasePin, prepare_tree, verify_release
from repo_platform.dev_native_review import DEV_REPOSITORY_ID, DevSource, MANIFEST as DEV_MANIFEST


SCOPE = "scripts/scope.py"
NORMALIZER = "scripts/normalize.py"
PREFERENCE = ".github/native-review.md"
ENROLLMENT = ".github/review-enrollments.json"
MANAGED = {SCOPE, NORMALIZER}
DEV_FILES = (
    ".github/native-review.md", "scripts/native_review_diff.py", "scripts/native_review_material.py",
    "scripts/native_review_publication.py", "scripts/native_review_readback.py",
    "scripts/native_review_scope.py", "scripts/review_evidence.py",
)
CONTROL_PATHS = (".github/test-shards.json", ".github/workflows/ci.yml", "scripts/reviewer_app.py",
                 ENROLLMENT, ".factory/review.yaml")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture_decode(pin, data):
    return {path: Member(*row) for path, row in json.loads(data).items()}


class GitDistributionTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for repo in (self.source, self.target):
            repo.mkdir()
            self.git(repo, "init", "-q")
        self.old_commit, self.old_digest = self.publish({SCOPE: b"scope one\n"})
        self.new_commit, self.new_digest = self.publish({SCOPE: b"scope two\n", NORMALIZER: b"normalizer\n"})
        self.old = ReleasePin(11, self.old_commit, "fixture.json", self.old_digest)
        self.new = ReleasePin(11, self.new_commit, "fixture.json", self.new_digest)
        self.write(self.target, ENROLLMENT, b"incumbent enrollment\n")
        self.base = self.commit(self.target)

    def git(self, repo, *argv, data=None):
        return subprocess.run(["git", "-C", str(repo), *argv], input=data, check=True, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout

    def write(self, repo, path, data):
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)

    def commit(self, repo):
        self.git(repo, "add", "-A")
        tree = self.git(repo, "write-tree").strip().decode()
        return self.commit_tree(repo, tree)

    def commit_tree(self, repo, tree):
        # Self-contained fixture commits without changing configured Git identity.
        raw = (f"tree {tree}\nauthor Fixture <fixture@example.invalid> 1700000000 +0000\n"
               f"committer Fixture <fixture@example.invalid> 1700000000 +0000\n\nfixture\n").encode()
        return self.git(repo, "hash-object", "-t", "commit", "-w", "--stdin", data=raw).strip().decode()

    def publish(self, files):
        for path, data in files.items():
            self.write(self.source, path, data)
        manifest = json.dumps({path: ["100644", len(value), digest(value)] for path, value in files.items()}).encode()
        self.write(self.source, "fixture.json", manifest)
        return self.commit(self.source), digest(manifest)

    def read(self, source_id, commit, path):
        if source_id != 11:
            raise ValueError("unknown fixture source")
        row = self.git(self.source, "ls-tree", commit, "--", path)
        mode, _, oid = row.split(b"\t")[0].split()
        return mode.decode(), self.git(self.source, "cat-file", "blob", oid.decode())

    def release(self, commit, pin, *, reader=None, source=11):
        return verify_release(ReleasePin(source, commit, "fixture.json", pin),
                              read=reader or self.read, decode=fixture_decode)

    def plan(self, base, before, after, *, paths=MANAGED):
        return prepare_tree(self.target, base, managed=paths, before=before, after=after,
                            read=self.read, decode=fixture_decode)

    def blob(self, revision, path):
        return self.git(self.target, "show", f"{revision}:{path}")

    def test_first_install_inherits_only_managed_sources_without_touching_live_checkout_or_index(self):
        self.write(self.target, PREFERENCE, b"explicit native-review preference\n")
        base = self.commit(self.target)
        self.write(self.target, ENROLLMENT, b"uncommitted owner change\n")
        index_before = (self.target / ".git/index").read_bytes()
        refs_before = self.git(self.target, "for-each-ref"), (self.target / ".git/HEAD").read_bytes()
        tree = self.plan(base, None, self.new)
        self.assertEqual(self.blob(tree, SCOPE), b"scope two\n")
        self.assertEqual(self.blob(tree, NORMALIZER), b"normalizer\n")
        self.assertEqual(self.blob(tree, PREFERENCE), b"explicit native-review preference\n")
        self.assertEqual(self.blob(tree, ENROLLMENT), b"incumbent enrollment\n")
        self.assertEqual((self.target / ENROLLMENT).read_bytes(), b"uncommitted owner change\n")
        self.assertFalse((self.target / SCOPE).exists())
        self.assertEqual((self.target / ".git/index").read_bytes(), index_before)
        self.assertEqual((self.git(self.target, "for-each-ref"), (self.target / ".git/HEAD").read_bytes()), refs_before)

    def test_exact_update_repeat_and_recovery(self):
        old_tree = self.plan(self.base, None, self.old)
        old = self.commit_tree(self.target, old_tree)
        new_tree = self.plan(old, self.old, self.new)
        new = self.commit_tree(self.target, new_tree)
        self.assertEqual(self.plan(new, self.new, self.new), new_tree)
        self.assertEqual(self.plan(new, self.new, self.old), old_tree)
        self.assertEqual(self.plan(old, self.old, None), self.git(
            self.target, "rev-parse", f"{self.base}^{{tree}}").strip().decode())

    def test_preparation_writes_use_isolated_git_configuration_and_index(self):
        hook_dir = self.root / "empty-hooks"
        hook_dir.mkdir()
        self.git(self.target, "config", "core.hooksPath", str(hook_dir))
        metadata = self.target.resolve() / ".git"
        live = {name: (metadata / name).read_bytes() for name in ("HEAD", "config", "index")}
        refs = self.git(self.target, "for-each-ref")
        commands = []
        run = subprocess.run

        def observe(argv, **kwargs):
            if "-C" in argv:
                directory = Path(argv[argv.index("-C") + 1])
                command = argv[argv.index("-C") + 2]
                if kwargs["env"].get("GIT_INDEX_FILE"):
                    commands.append(command)
                    self.assertNotEqual(directory, self.target.resolve())
                    self.assertEqual(directory, Path(kwargs["env"]["GIT_INDEX_FILE"]).parent)
                    self.assertIn(f"core.hooksPath={os.devnull}", argv)
                    self.assertIn("core.fsmonitor=false", argv)
                    self.assertEqual(kwargs["env"]["GIT_OBJECT_DIRECTORY"], str(metadata / "objects"))
                    self.assertEqual(kwargs["env"]["GIT_CONFIG_GLOBAL"], os.devnull)
                    self.assertEqual(kwargs["env"]["GIT_CONFIG_NOSYSTEM"], "1")
            return run(argv, **kwargs)

        with patch("repo_platform.review_evidence_pins.subprocess.run", side_effect=observe):
            old_tree = self.plan(self.base, None, self.old)
            old = self.commit_tree(self.target, old_tree)
            updated = self.plan(old, self.old, self.new)
            new = self.commit_tree(self.target, updated)
            self.assertEqual(self.plan(new, self.new, self.old), old_tree)
        self.assertEqual(commands, ["read-tree", "hash-object", "update-index", "write-tree",
                                    "read-tree", "hash-object", "hash-object", "update-index", "write-tree",
                                    "read-tree", "hash-object", "update-index", "write-tree"])
        self.assertEqual({name: (metadata / name).read_bytes() for name in live}, live)
        self.assertEqual(self.git(self.target, "for-each-ref"), refs)
        self.assertFalse((self.target / SCOPE).exists())
        self.assertFalse((self.target / NORMALIZER).exists())

    def test_destination_requires_a_full_commit_in_its_object_format(self):
        self.target = self.root / "sha256-target"
        self.target.mkdir()
        self.git(self.target, "init", "-q", "--object-format=sha256")
        self.write(self.target, ENROLLMENT, b"SHA-256 destination\n")
        base = self.commit(self.target)
        self.assertEqual(len(base), 64)
        for invalid in (base[:40], base[:63], "0" * 64):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "destination"):
                self.plan(invalid, None, self.new)
        tree = self.plan(base, None, self.new)
        self.assertEqual(len(tree), 64)
        self.assertEqual(self.blob(tree, SCOPE), b"scope two\n")
        installed = self.commit_tree(self.target, tree)
        self.assertEqual(self.plan(installed, self.new, None),
                         self.git(self.target, "rev-parse", f"{base}^{{tree}}").strip().decode())

    def test_existing_owned_path_is_not_acquired_without_exact_preimage(self):
        self.write(self.target, SCOPE, b"owner-specific source\n")
        base = self.commit(self.target)
        for before, after in ((None, self.new), (self.old, self.new), (self.old, None)):
            with self.subTest(before=before, after=after), self.assertRaisesRegex(ValueError, "preimage"):
                self.plan(base, before, after)
        self.assertEqual(self.blob(base, SCOPE), b"owner-specific source\n")

    def test_mode_and_parent_alias_are_not_treated_as_absence_or_verified_ownership(self):
        self.write(self.target, SCOPE, b"scope one\n")
        (self.target / SCOPE).chmod(0o755)
        with self.assertRaisesRegex(ValueError, "preimage"):
            self.plan(self.commit(self.target), self.old, self.new)
        (self.target / SCOPE).unlink()
        (self.target / "scripts").rmdir()
        self.write(self.target, "Scripts/owner.txt", b"existing path\n")
        with self.assertRaisesRegex(ValueError, "case-insensitive"):
            self.plan(self.commit(self.target), None, self.new)

    def test_manifest_and_all_member_pins_are_required(self):
        for commit, checksum in ((self.new_commit[:7], self.new_digest), (self.new_commit, self.old_digest)):
            with self.subTest(commit=commit, checksum=checksum), self.assertRaises(ValueError):
                self.release(commit, checksum)
        for problem in ("wrong-mode", "bad-length", "wrong-bytes"):
            def altered(source, commit, path):
                mode, data = self.read(source, commit, path)
                if path == NORMALIZER:
                    return {
                        "wrong-mode": ("120000", data),
                        "bad-length": (mode, data + b"\n"),
                        "wrong-bytes": (mode, b"N" + data[1:]),
                    }[problem]
                return mode, data

            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, NORMALIZER):
                self.release(self.new_commit, self.new_digest, reader=altered)
        with self.assertRaisesRegex(ValueError, "unknown fixture source"):
            self.release(self.new_commit, self.new_digest, source=12)

    def test_generic_preparation_refuses_paths_outside_the_supplied_inventory(self):
        commit, checksum = self.publish({ENROLLMENT: b"replacement\n"})
        release = ReleasePin(11, commit, "fixture.json", checksum)
        with self.assertRaisesRegex(ValueError, "managed set"):
            self.plan(self.base, None, release)

    def test_install_and_recovery_reject_an_unverified_pin(self):
        invalid = replace(self.old, manifest_digest=self.new.manifest_digest)
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.plan(self.base, None, invalid)
        new = self.commit_tree(self.target, self.plan(self.base, None, self.new))
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.plan(new, self.new, invalid)

    def test_destination_cannot_be_an_implicit_parent_worktree(self):
        with self.assertRaisesRegex(ValueError, "worktree root"):
            prepare_tree(self.target / ".github", self.base, managed=MANAGED, before=None,
                         after=self.new, read=self.read, decode=fixture_decode)

    def dev_package(self, payloads, *, activation="inactive", alter=None):
        for path, data in payloads.items():
            self.write(self.source, path, data)
        manifest = {
            "schema": "dev-native-review-package/v1", "activation": activation,
            "files": [{"path": path, "sha256": digest(payloads[path])} for path in DEV_FILES],
        }
        if alter is not None:
            alter(manifest["files"])
        raw = json.dumps(manifest).encode()
        self.write(self.source, DEV_MANIFEST, raw)
        return f"{self.commit(self.source)}:{digest(raw)}"

    def cli(self, base, before, after, *extra):
        script = Path(__file__).resolve().parents[1] / "scripts/prepare-native-review-source.py"
        return subprocess.run([sys.executable, "-I", "-B", str(script), "--dev-source", str(self.source),
                               "--destination", str(self.target), "--base", base, "--before", before,
                               "--after", after, *extra], capture_output=True, text=True, env=self.env)

    def test_real_cli_prepares_updates_and_recovers_dev_format_source(self):
        payloads = {path: path.encode() + b"\n" for path in DEV_FILES}
        old = self.dev_package(payloads)
        for path in CONTROL_PATHS:
            self.write(self.target, path, f"incumbent: {path}\n".encode())
        base = self.commit(self.target)
        installed = self.cli(base, "absent", old)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        old_tree = installed.stdout.strip()
        for path, data in payloads.items():
            self.assertEqual(self.blob(old_tree, path), data)
        for path in CONTROL_PATHS:
            self.assertEqual(self.blob(old_tree, path), f"incumbent: {path}\n".encode())
        old_base = self.commit_tree(self.target, old_tree)
        second = DEV_FILES[-1]
        new = self.dev_package({**payloads, second: b"revised exact member\n"})
        updated = self.cli(old_base, old, new)
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(self.blob(updated.stdout.strip(), second), b"revised exact member\n")
        new_base = self.commit_tree(self.target, updated.stdout.strip())
        recovered = self.cli(new_base, new, old)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(recovered.stdout.strip(), old_tree)
        absent = self.cli(old_base, old, "absent")
        self.assertEqual(absent.returncode, 0, absent.stderr)
        self.assertEqual(absent.stdout.strip(), self.git(
            self.target, "rev-parse", f"{base}^{{tree}}").decode().strip())

    def test_real_cli_requires_sha1_dev_source_for_the_release_pin(self):
        payloads = {path: path.encode() + b"\n" for path in DEV_FILES}
        sha1_pin = self.dev_package(payloads)
        installed = self.cli(self.base, "absent", sha1_pin)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.blob(installed.stdout.strip(), DEV_FILES[0]), payloads[DEV_FILES[0]])

        self.source = self.root / "sha256-source"
        self.source.mkdir()
        self.git(self.source, "init", "-q", "--object-format=sha256")
        revision, checksum = self.dev_package(payloads).split(":")
        self.assertEqual(len(revision), 64)
        for candidate in (revision[:40], revision):
            with self.subTest(length=len(candidate)):
                result = self.cli(self.base, "absent", f"{candidate}:{checksum}")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("SHA-1", result.stderr)

    def test_dev_source_reader_requires_a_literal_full_commit_id(self):
        payloads = {path: path.encode() for path in DEV_FILES}
        revision, _ = self.dev_package(payloads).split(":")
        reader = DevSource(self.source)
        self.assertEqual(reader.read(DEV_REPOSITORY_ID, revision, DEV_FILES[0]),
                         ("100644", payloads[DEV_FILES[0]]))
        for alias in (revision[:12], f"{revision}^{{commit}}", revision.upper()):
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, "exact Dev SHA-1 commit"):
                reader.read(DEV_REPOSITORY_ID, alias, DEV_FILES[0])
        source_tree = self.git(self.source, "rev-parse", f"{revision}^{{tree}}").decode().strip()
        with self.assertRaisesRegex(ValueError, "pin is not a commit"):
            reader.read(DEV_REPOSITORY_ID, source_tree, DEV_FILES[0])
        with self.assertRaisesRegex(ValueError, "could not read exact Dev Git objects"):
            reader.read(DEV_REPOSITORY_ID, "0" * 40, DEV_FILES[0])

    def test_real_cli_refuses_enabled_partial_or_foreign_manifest_members_and_preference_drift(self):
        payloads = {path: path.encode() for path in DEV_FILES}
        for options, pattern in (
            ({"activation": "enabled"}, "inactive"),
            ({"alter": lambda rows: rows.pop()}, "inventory"),
            ({"alter": lambda rows: rows.append(rows[0])}, "inventory"),
            ({"alter": lambda rows: rows[0].update(sha256="0" * 64)}, "differs"),
        ):
            with self.subTest(options=options):
                result = self.cli(self.base, "absent", self.dev_package(payloads, **options))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(pattern, result.stderr)

        for path in CONTROL_PATHS:
            with self.subTest(path=path):
                self.write(self.source, path, b"not distributable")
                foreign = self.dev_package(payloads, alter=lambda rows: rows[0].update(
                    path=path, sha256=digest(b"not distributable")))
                result = self.cli(self.base, "absent", foreign)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("inventory", result.stderr)

        approved = self.dev_package(payloads)
        override = self.cli(self.base, "absent", approved, "--manage", ENROLLMENT)
        self.assertEqual(override.returncode, 2, override.stdout)
        self.assertIn("unrecognized arguments", override.stderr)
        self.write(self.target, DEV_FILES[0], b"repository-specific review guidance\n")
        custom = self.commit(self.target)
        result = self.cli(custom, "absent", approved)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("preimage", result.stderr)
        self.assertEqual(self.blob(custom, DEV_FILES[0]), b"repository-specific review guidance\n")
