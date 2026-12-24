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
from repo_platform import native_review_audit as audit, native_review_release as release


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

    def test_distribution_pin_install_repeat_adopt_update_and_reverse(self):
        root = Path(__file__).resolve().parents[1]
        platform = self.root / "distribution"
        platform.mkdir()
        self.git(platform, "init", "-q")
        options = ["--distribution-source", str(platform)]
        files = {path: path.encode() + b"\n" for path in DEV_FILES}
        companions = {path: path.encode() + b" fixture\n" for path in release.COMPANIONS}
        artifacts = {path: (root / path).read_bytes() for path in release.ARTIFACTS}
        for path, data in companions.items():
            self.write(self.source, path, data)
        for path, data in artifacts.items():
            self.write(platform, path, data)

        def rows(entries):
            return [{"path": path, "bytes": len(data), "sha256": digest(data)} for path, data in entries.items()]

        def publish(dev_pin, **overrides):
            manifest = {"schema": release.SCHEMA, "activation": "inactive",
                        "dev": {"repository_id": DEV_REPOSITORY_ID, "pin": dev_pin, "companions": rows(companions)},
                        "artifacts": rows(artifacts)} | overrides
            raw = json.dumps(manifest).encode()
            self.write(platform, release.MANIFEST, raw)
            return f"{self.commit(platform)}:{digest(raw)}"

        def tree(base, before, after):
            prepared = self.cli(base, before, after, *options)
            self.assertEqual(prepared.returncode, 0, prepared.stderr)
            return prepared.stdout.strip()

        dev = self.dev_package(files)
        initial = publish(dev)
        for path in CONTROL_PATHS:
            self.write(self.target, path, f"user-owned: {path}\n".encode())
        base = self.commit(self.target)
        self.write(self.target, ENROLLMENT, b"dirty owner settings\n")
        index = (self.target / ".git/index").read_bytes()
        refs = self.git(self.target, "for-each-ref")
        installed_tree = tree(base, "absent", initial)
        installed = self.commit_tree(self.target, installed_tree)
        self.assertEqual(tree(installed, initial, initial), installed_tree)
        self.assertEqual(self.git(self.target, "diff", "--name-only", base, installed).decode().splitlines(),
                         sorted(DEV_FILES))
        for path, data in files.items():
            self.assertEqual(self.blob(installed, path), data)
        for path in CONTROL_PATHS:
            self.assertEqual(self.blob(installed, path), self.blob(base, path))
        next_pin = publish(self.dev_package(files | {DEV_FILES[-1]: b"fixture successor\n"}))
        updated = self.commit_tree(self.target, tree(installed, initial, next_pin))
        self.assertEqual(self.blob(updated, DEV_FILES[-1]), b"fixture successor\n")
        self.assertEqual(tree(updated, next_pin, initial), installed_tree)
        self.assertEqual(tree(installed, initial, "absent"), self.git(
            self.target, "rev-parse", f"{base}^{{tree}}").decode().strip())
        self.assertEqual((self.target / ".git/index").read_bytes(), index)
        self.assertEqual(self.git(self.target, "for-each-ref"), refs)
        self.assertEqual((self.target / ENROLLMENT).read_bytes(), b"dirty owner settings\n")

        wrong = initial.split(":")[0] + ":" + "0" * 64
        wrong_dev = {"repository_id": 123, "pin": dev, "companions": rows(companions)}
        stale = {"repository_id": DEV_REPOSITORY_ID, "pin": dev,
                 "companions": rows(companions | {release.COMPANIONS[0]: b"other content"})}
        template = release.PACKAGE + "workflow.json"
        self.write(platform, template, b"altered template\n")
        changed = publish(dev)
        self.write(platform, template, artifacts[template])
        for pin, expected in ((dev, "Git objects"), (wrong, "manifest differs"),
                              (changed, "member differs"), (publish(dev, dev=wrong_dev), "selection"),
                              (publish(dev, dev=stale), "companion differs"),
                              (publish(dev, activation="enabled"), "inactive")):
            with self.subTest(expected=expected):
                refused = self.cli(base, "absent", pin, *options)
                self.assertEqual(refused.returncode, 1, refused.stdout)
                self.assertIn(expected, refused.stderr)
        self.write(self.target, DEV_FILES[0], b"repository-owned guidance\n")
        refused = self.cli(self.commit(self.target), "absent", initial, *options)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn("preimage", refused.stderr)

    def test_audit_cli_checks_the_manifest_bound_copy_against_independent_objects(self):
        platform = self.root / "distribution"
        platform.mkdir()
        self.git(platform, "init", "-q")
        companions = {path: f"companion source: {path}\n".encode() for path in release.COMPANIONS}
        for path, data in companions.items():
            self.write(self.source, path, data)
        payloads = {path: path.encode() for path in DEV_FILES}
        payloads[DEV_FILES[0]] = b"````\nno final newline"
        dev_pin = self.dev_package(payloads)
        exact = audit.render(self.source, dev_pin)
        self.assertFalse(exact.endswith(b"\n\n"))
        self.assertIn(b"`````\n````\nno final newline\n`````\n", exact)
        self.assertEqual(exact, audit.render(self.source, dev_pin))
        revision = dev_pin.split(":")[0]
        commit = self.git(self.source, "cat-file", "commit", revision)
        section = exact.split(f"## Commit `{revision}` ({len(commit)} bytes)\n\n```\n".encode(), 1)[1]
        displayed = section.split(b"\n```\n", 1)[0].split(b"\n")
        self.assertTrue(all(line.endswith(b"|") for line in displayed))
        self.assertEqual(b"\n".join(line[:-1] for line in displayed), commit)
        artifacts = {path: b"distribution material\n" for path in release.ARTIFACTS}
        artifacts[release.AUDIT] = exact

        def rows(entries):
            return [{"path": p, "bytes": len(data), "sha256": digest(data)} for p, data in entries.items()]

        def publish(value=dev_pin, entries=artifacts):
            raw = json.dumps({
                "schema": release.SCHEMA, "activation": "inactive",
                "dev": {"repository_id": DEV_REPOSITORY_ID, "pin": value, "companions": rows(companions)},
                "artifacts": rows(entries),
            }).encode()
            self.write(platform, release.MANIFEST, raw)
            return f"{self.commit(platform)}:{digest(raw)}"

        def run(pin, source=self.source):
            script = Path(__file__).resolve().parents[1] / "scripts/verify-native-review-audit.py"
            return subprocess.run(
                [sys.executable, "-I", "-B", str(script), "--distribution-source", str(platform),
                 "--dev-source", str(source), "--release", pin], capture_output=True, text=True, env=self.env,
            )

        for path, data in artifacts.items():
            self.write(platform, path, data)
        accepted = publish()
        passed = run(accepted)
        self.assertEqual((passed.returncode, passed.stdout), (0, "Exact Dev audit copy verified\n"), passed.stderr)

        audit_file = platform / release.AUDIT
        altered = exact.replace(b"no final newline", b"no final NEWLINE", 1)
        self.assertNotEqual(exact, altered)
        audit_file.write_bytes(altered)
        cases = [(publish(), "member differs"),
                 (publish(entries=artifacts | {release.AUDIT: altered}), "audit copy differs")]
        audit_file.unlink()
        cases.append((publish(), "missing an exact file"))
        audit_file.write_bytes(exact)
        audit_file.chmod(0o755)
        cases.append((publish(), "regular Git blobs"))
        audit_file.chmod(0o644)
        cases.append((publish(entries={p: data for p, data in artifacts.items() if p != release.AUDIT}), "inventory"))
        else_pin = self.dev_package(payloads | {DEV_FILES[0]: b"other exact Dev commit"})
        cases.append((publish(else_pin), "audit copy differs"))
        oid, checksum = dev_pin.split(":")
        cases.append((publish("0" * len(oid) + ":" + checksum), "Git objects"))
        cases.append((publish(oid + ":" + "0" * len(checksum)), "manifest differs"))
        for pin, expected in cases:
            with self.subTest(expected=expected):
                refused = run(pin)
                self.assertEqual(refused.returncode, 1, refused.stdout)
                self.assertIn(expected, refused.stderr)
        self.assertEqual(run(accepted, platform).returncode, 1)
        refused = self.cli(self.base, "absent", cases[0][0], "--distribution-source", str(platform))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("member differs", refused.stderr)

    def test_audit_rejects_wrong_tree_or_blob_and_missing_or_wrong_mode_upstream_member(self):
        for path in release.COMPANIONS:
            self.write(self.source, path, b"companion source\n")
        payloads = {path: path.encode() for path in DEV_FILES}
        pin = self.dev_package(payloads)
        repo_git = DevSource.git

        def wrong_tree(reader, *args):
            if args[:2] == ("ls-tree", "-z"):
                return b""
            return repo_git(reader, *args)

        with patch.object(DevSource, "git", wrong_tree), self.assertRaisesRegex(ValueError, "tree object differs"):
            audit.render(self.source, pin)
        with self.assertRaisesRegex(ValueError, "blob object differs"):
            audit.check_object("blob", "0" * 40, b"not the expected blob")
        revision, checksum = pin.split(":")
        path = self.source / DEV_FILES[0]
        path.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "regular Git blobs"):
            audit.render(self.source, f"{self.commit(self.source)}:{checksum}")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "missing an exact file"):
            audit.render(self.source, f"{self.commit(self.source)}:{checksum}")
        with self.assertRaisesRegex(ValueError, "commit object differs"):
            audit.check_object("commit", revision, b"not the expected commit")

    def test_distribution_workflow_is_dormant_with_protected_events_and_safe_defaults(self):
        root = Path(__file__).resolve().parents[1] / release.PACKAGE
        defaults, enrollment, workflow = (json.loads((root / file).read_bytes()) for file in
                                          ("defaults.json", "enrollment.json", "workflow.json"))
        self.assertIs(defaults["activation"], False)
        self.assertIsNone(defaults["selected_provider"])
        self.assertEqual(defaults["fallback"], [])
        self.assertIs(enrollment["activation"], False)
        self.assertIsNone(enrollment["repository_id"])
        selector = enrollment["signer_policy_addition"]["@native-v1"]
        self.assertEqual(selector, dict.fromkeys(("provider", "workflow_ref", "instructions_sha256",
                                                  "rubric_sha256", "policy_sha256", "policy")))
        self.assertEqual(workflow["on"], {"pull_request_target": {"branches": ["main"],
                                                                "types": ["opened", "synchronize"]}})
        self.assertEqual(workflow["permissions"], {})
        self.assertIs(workflow["concurrency"]["cancel-in-progress"], False)
        preflight, factory = (workflow["jobs"][key] for key in ("preflight", "factory"))
        self.assertEqual(preflight["if"], "${{ false }}")
        self.assertEqual(factory["needs"], "preflight")
        for job in (preflight, factory):
            self.assertEqual(job["steps"][0]["with"], {"ref": "${{ github.sha }}", "persist-credentials": False})
            self.assertEqual(job["permissions"]["contents"], "read")
        stock, = [step for step in factory["steps"] if step.get("uses") == defaults["factory_action"]]
        self.assertIn("steps.recheck.outputs.eligible", stock["if"])
        self.assertEqual({k: stock["with"][k] for k in defaults["factory_inputs"]}, defaults["factory_inputs"])
        self.assertEqual({k: stock["with"][k] for k in ("auto_fix", "fix_mode", "ci_steward", "include_suggestions")},
                         {"auto_fix": "false", "fix_mode": "off", "ci_steward": "false", "include_suggestions": "false"})
        observer, = [step for step in factory["steps"] if step.get("uses") == "./.github/actions/native-review-observe"]
        self.assertEqual(defaults["signed_publication"], {
            "contract": "dev-normalized-publication/v1", "helper": "publish_normalized_review",
            "deadline_source": "authenticated-evidence-start-plus-selected-max-age",
            "post_refresh_paths": ["/git/tags", "/git/refs"], "uncertain_outcome": "reconcile-without-replay",
        })
        self.assertEqual(observer["with"], {"publication_contract": defaults["signed_publication"]["contract"]})

    def test_committed_release_manifest_binds_every_distribution_artifact(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / release.MANIFEST).read_bytes())
        self.assertEqual(set(manifest), {"schema", "activation", "dev", "artifacts"})
        self.assertEqual(manifest["schema"], release.SCHEMA)
        self.assertEqual(manifest["activation"], "inactive")
        self.assertEqual(manifest["dev"]["repository_id"], DEV_REPOSITORY_ID)
        self.assertRegex(manifest["dev"]["pin"], r"\A[0-9a-f]{40}:[0-9a-f]{64}\Z")
        self.assertEqual([row["path"] for row in manifest["dev"]["companions"]], list(release.COMPANIONS))
        self.assertEqual(manifest["artifacts"], [
            {"path": path, "bytes": len(data), "sha256": digest(data)}
            for path in release.ARTIFACTS for data in [(root / path).read_bytes()]
        ])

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
