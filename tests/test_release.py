"""Offline release-contract tests: python3 -m unittest discover -s tests -v."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


collector = load_script("collect_release")
publisher = load_script("publish_release")
REAL_TOOL_OUTPUT = collector.tool_output
CERT = "-----BEGIN CERTIFICATE-----\nY2VydGlmaWNhdGU=\n-----END CERTIFICATE-----"
SIGNER = hashlib.sha256(b"certificate").hexdigest()


class FakeGitHub:
    """Offline canonical GitHub lifecycle with asset bytes and persistent drafts."""
    def __init__(self, baseline=None, existing=False, releases_without_latest=False):
        self.baseline = copy.deepcopy(baseline)
        self.releases_without_latest = releases_without_latest
        self.calls = []
        self.uploaded = {}
        self.draft = None
        self.ref = {"object": {"sha": "a" * 40}} if existing else None
        self.upload_failure = False
        self.bad_inventory = False
        self.bad_digest = False
        self.before_publish = None
        self.asset_bytes = {}
        if existing:
            info = copy.deepcopy(baseline)
            info.update(versionName="v1.2.3", versionCode=20)
            data = json.dumps(info).encode()
            self.asset_bytes[8] = data
            self.draft = {"id": 99, "tag_name": "v1.2.3", "draft": False, "prerelease": False,
                          "assets": [self.asset(8, "build-info.json", data)]}

    def asset(self, ident, name, data):
        return {"id": ident, "name": name, "size": len(data), "state": "uploaded",
                "digest": "sha256:" + hashlib.sha256(data).hexdigest()}

    def api(self, endpoint, method="GET", payload=None, missing_ok=False, binary=False):
        self.calls.append((endpoint, method, copy.deepcopy(payload)))
        suffix = endpoint.removeprefix("repos/owner/project")
        if suffix == "":
            return {"full_name": "owner/project"}
        if suffix.startswith("/git/commits/"):
            return {"sha": suffix.rsplit("/", 1)[1]}
        if method == "POST" and suffix == "/releases":
            self.draft = dict(payload, id=99, assets=[])
            return copy.deepcopy(self.draft)
        if method in ("PATCH", "POST") and suffix.startswith("/git/refs"):
            self.ref = {"object": {"sha": payload["sha"]}}
            return copy.deepcopy(self.ref)
        if method == "PATCH" and suffix == "/releases/99":
            self.draft.update(payload)
            return dict(copy.deepcopy(self.draft), html_url="https://example.test/release")
        if method == "DELETE" and suffix.startswith("/releases/assets/"):
            ident = int(suffix.rsplit("/", 1)[1])
            self.draft["assets"] = [a for a in self.draft["assets"] if a["id"] != ident]
            return None
        if suffix == "/releases/latest":
            if self.before_publish and self.draft:
                self.before_publish(self)
            if self.baseline is None:
                return None
            return {"id": 1, "draft": False, "prerelease": False,
                    "assets": [{"id": 7, "name": "build-info.json"}]}
        if suffix == "/releases/assets/7":
            return json.dumps(self.baseline).encode()
        if suffix.startswith("/releases/assets/"):
            return self.asset_bytes[int(suffix.rsplit("/", 1)[1])]
        if suffix.startswith("/releases?"):
            if self.releases_without_latest:
                return [{"id": 5, "draft": False}]
            return [copy.deepcopy(self.draft)] if self.draft else []
        if suffix.startswith("/releases/tags/"):
            return copy.deepcopy(self.draft)
        if suffix.startswith("/git/ref/tags/"):
            return copy.deepcopy(self.ref)
        if suffix == "/releases/99":
            result = copy.deepcopy(self.draft)
            if self.bad_inventory:
                result["assets"] = []
            if self.bad_digest:
                result["assets"][0]["digest"] = "sha256:" + "0" * 64
            return result
        raise AssertionError(f"Unexpected GitHub API call: {endpoint} {method}")

    def upload(self, repo, tag, paths):
        self.calls.append(("upload", tag, None))
        if self.upload_failure:
            raise collector.ReleaseError("upload failed")
        self.uploaded = {p.name: p.read_bytes() for p in paths}
        self.draft["assets"] = []
        for ident, p in enumerate(paths, 100):
            data = p.read_bytes()
            self.asset_bytes[ident] = data
            self.draft["assets"].append(self.asset(ident, p.name, data))

    @property
    def mutations(self):
        return [c for c in self.calls if c[1] in ("POST", "PATCH", "DELETE") or c[0] == "upload"]


class ReleaseFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.dist = self.root / "dist"
        self.config = self.root / "branding.properties"
        self.values = {"appId": "io.example.quarry", "appLabel": "Quarry", "codename": "quarry",
                       "repo": "owner/project", "moduleUpdateJson": "https://example.test/update.json",
                       "signerSha256": SIGNER, "minVersionCode": "10"}
        self.write_config()
        self.tools = self.root / "build-tools" / "35.0.0"
        self.tools.mkdir(parents=True)
        for name in ("aapt2", "apksigner"):
            (self.tools / name).touch()
        self.provenance = {"upstreamRef": "main", "upstreamSha": "a" * 40,
                           "configSha": "b" * 40, "buildRun": "1234-2", "identityMode": "stable"}
        collector.write_json(self.raw / "provenance.json", self.provenance)
        collector.write_json(self.raw / "patch-report.json", {"ok": True, "mode": "stable", "upstreamSha": "a" * 40})
        self.version = "v1.2.3"
        self.code = 20
        self.app_id = self.values["appId"]
        self.label = self.values["appLabel"]
        self.certificate = CERT
        self.make_variant("release")
        self.tool_mock = mock.patch.object(collector, "tool_output", side_effect=self.tool_output)
        self.tool_mock.start()
        self.addCleanup(self.tool_mock.stop)

    def write_config(self):
        self.config.write_text("\n".join(f"{k}={v}" for k, v in self.values.items()), encoding="utf-8")

    def make_variant(self, variant, overrides=None, missing_abi=None, embedded=b"fake verified apk"):
        apk_dir = self.raw / f"app/build/outputs/apk/{variant}"
        module_dir = self.raw / f"zygote/build/outputs/magisk/{variant}"
        apk_dir.mkdir(parents=True, exist_ok=True)
        module_dir.mkdir(parents=True, exist_ok=True)
        apk = apk_dir / "app.apk"
        apk.write_bytes(b"fake verified apk")
        module = module_dir / "module.zip"
        props = {"id": "quarry", "version": self.version, "versionCode": str(self.code),
                 "updateJson": self.values["moduleUpdateJson"]}
        props.update(overrides or {})
        with zipfile.ZipFile(module, "w") as archive:
            archive.writestr("module.prop", "\n".join(f"{k}={v}" for k, v in props.items()))
            archive.writestr("manager.apk", embedded)
            for abi in collector.ABIS:
                if abi != missing_abi:
                    archive.writestr(f"zygisk/{abi}.so", b"ELF fixture")
        return apk, module

    def tool_output(self, command):
        if Path(command[0]).name == "apksigner":
            self.assertEqual(command[1:3], ["verify", "--print-certs-pem"])
            return "Signer #1 certificate PEM:\n" + self.certificate
        return (f"package: name='{self.app_id}' versionCode='{self.code}' versionName='{self.version}'\n"
                f"application-label:'{self.label}'\n")

    def collect(self, **kwargs):
        return collector.collect(self.raw, self.dist, self.config, tools_path=self.tools, **kwargs)

    def baseline(self, code=19, **changes):
        info = {"versionName": "v1.2.2", "versionCode": code, "packageName": self.values["appId"],
                "signerSha256": SIGNER, "repository": "owner/project"}
        info.update(changes)
        return info

    def assert_not_published(self, gh):
        self.assertFalse(any(method == "PATCH" and payload.get("draft") is False
                             for _, method, payload in gh.calls))


class CollectorTests(ReleaseFixture):
    def test_default_release_metadata_checksums_and_no_debug_requirement(self):
        info = self.collect()
        self.assertEqual(info["variants"], ["release"])
        self.assertEqual(info["upstreamSha"], self.provenance["upstreamSha"])
        self.assertEqual(info["identityMode"], "stable")
        self.assertEqual(info["versionName"], "v1.2.3")
        self.assertEqual(len(list(self.dist.glob("*.apk"))), 1)
        update = collector.load_json(self.dist / "update.json")
        self.assertEqual(update["zipUrl"], "https://github.com/owner/project/releases/download/v1.2.3/Quarry-v1.2.3-release.zip")
        self.assertIn("Version code: `20`", (self.dist / "RELEASE-NOTES.md").read_text())
        verified, names = publisher.verify_dist(self.dist)
        self.assertEqual(verified, info)
        self.assertIn("SHA256SUMS.txt", names)

    def test_optional_debug(self):
        self.make_variant("debug")
        info = self.collect(include_debug=True)
        self.assertEqual(info["variants"], ["release", "debug"])
        self.assertTrue((self.dist / "Quarry-v1.2.3-debug.zip").is_file())

    def test_debug_missing_fails_without_partial_output(self):
        with self.assertRaisesRegex(collector.ReleaseError, "exactly one apk"):
            self.collect(include_debug=True)
        self.assertFalse(self.dist.exists())

    def test_debug_version_mismatch(self):
        self.make_variant("debug")
        original = self.tool_output
        def output(command):
            result = original(command)
            return result.replace("versionCode='20'", "versionCode='21'") if "debug" in str(command[-1]) else result
        with mock.patch.object(collector, "tool_output", side_effect=output):
            with self.assertRaisesRegex(collector.ReleaseError, "identities or versions differ"):
                self.collect(include_debug=True)

    def test_package_label_minimum_and_signer_are_pinned(self):
        for attribute, bad, pattern in (("app_id", "other.app", "package mismatch"),
                                         ("label", "Other", "label mismatch"),
                                         ("code", 9, "configured minimum"),
                                         ("certificate", CERT.replace("Y2VydGlmaWNhdGU=", "b3RoZXI="), "pinned signer")):
            with self.subTest(attribute=attribute):
                old = getattr(self, attribute)
                setattr(self, attribute, bad)
                with self.assertRaisesRegex(collector.ReleaseError, pattern):
                    self.collect()
                setattr(self, attribute, old)

    def test_missing_pem_and_multiple_signers_fail(self):
        for certificates in ("Signer SHA256: " + SIGNER, CERT + "\n" + CERT.replace("Y2VydGlmaWNhdGU=", "b3RoZXI=")):
            self.certificate = certificates
            with self.assertRaises(collector.ReleaseError):
                self.collect()

    def test_missing_signer_pin_fails(self):
        del self.values["signerSha256"]
        self.write_config()
        with self.assertRaisesRegex(collector.ReleaseError, "signerSha256"):
            self.collect()

    def test_colon_uppercase_fingerprint_normalized(self):
        self.values["signerSha256"] = ":".join(SIGNER[i:i+2] for i in range(0, 64, 2)).upper()
        self.write_config()
        self.assertEqual(self.collect()["signerSha256"], SIGNER)

    def test_module_metadata_abi_and_embedded_apk(self):
        cases = [{"overrides": {"id": "wrong"}}, {"overrides": {"version": "wrong"}},
                 {"overrides": {"versionCode": "21"}}, {"overrides": {"updateJson": "wrong"}},
                 {"missing_abi": "x86_64"}, {"embedded": b"different"}]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                self.make_variant("release", **kwargs)
                with self.assertRaises(collector.ReleaseError):
                    self.collect()
                self.assertFalse(self.dist.exists())

    def test_unsafe_version_names_rejected_without_oss_restriction(self):
        for version in ("../escape", "v/1", "v 1", "v\n1", "-option", "v..1", "v\\1"):
            self.version = version
            with self.subTest(version=version), self.assertRaises(collector.ReleaseError):
                self.collect()
        self.version = "2026.12-beta+1"
        self.make_variant("release")
        self.assertEqual(self.collect()["versionName"], self.version)

    def test_baseline_identity_but_older_version_is_collectible(self):
        path = self.root / "baseline.json"
        collector.write_json(path, self.baseline(code=30))
        self.assertEqual(self.collect(baseline=path)["baseline"]["versionCode"], 30)

    def test_baseline_identity_mismatch(self):
        path = self.root / "baseline.json"
        for changes in ({"packageName": "other.app"}, {"signerSha256": "0" * 64}):
            collector.write_json(path, self.baseline(**changes))
            with self.assertRaises(collector.ReleaseError):
                self.collect(baseline=path)

    def test_config_json_and_properties_duplicates(self):
        self.config.write_text(json.dumps(self.values))
        self.assertEqual(self.collect()["packageName"], self.values["appId"])
        with self.assertRaisesRegex(collector.ReleaseError, "Duplicate"):
            collector.properties("id=one\nid=two")

    def test_missing_provenance_field_and_patch_report(self):
        del self.provenance["configSha"]
        collector.write_json(self.raw / "provenance.json", self.provenance)
        with self.assertRaisesRegex(collector.ReleaseError, "configSha"):
            self.collect()
        self.provenance["configSha"] = "x"
        collector.write_json(self.raw / "provenance.json", self.provenance)
        (self.raw / "patch-report.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.collect()

    def test_multiple_apks_and_stale_dist_fail(self):
        duplicate = self.raw / "app/build/outputs/apk/release/extra.apk"
        duplicate.touch()
        with self.assertRaisesRegex(collector.ReleaseError, "exactly one apk"):
            self.collect()
        duplicate.unlink()
        self.dist.mkdir()
        (self.dist / "stale.txt").touch()
        with self.assertRaisesRegex(collector.ReleaseError, "absent or empty"):
            self.collect()

    def test_empty_existing_dist_supported(self):
        self.dist.mkdir()
        self.collect()
        self.assertTrue((self.dist / "build-info.json").is_file())

    def test_android_sdk_selection_numeric_not_lexicographic(self):
        other = self.tools.parent / "9.0.0"
        preview = self.tools.parent / "36.0.0-rc1"
        for path in (other, preview):
            path.mkdir()
            for name in ("aapt2", "apksigner"):
                (path / name).touch()
        with mock.patch.dict(os.environ, {"ANDROID_HOME": str(self.tools.parent.parent)}, clear=True):
            self.assertEqual(collector.build_tools(), self.tools)
        with mock.patch.dict(os.environ, {"ANDROID_SDK_ROOT": str(self.tools.parent.parent)}, clear=True):
            self.assertEqual(collector.build_tools(), self.tools)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(collector.ReleaseError, "ANDROID_HOME"):
                collector.build_tools()

    def test_tool_failure_is_not_ignored(self):
        with mock.patch.object(collector.subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, "apksigner", output="bad signature")):
            with self.assertRaisesRegex(collector.ReleaseError, "bad signature"):
                REAL_TOOL_OUTPUT(["apksigner"])

    def test_patch_report_must_match_provenance(self):
        for report in ({"mode": "minimal", "upstreamSha": "a" * 40},
                       {"mode": "stable", "upstreamSha": "f" * 40}):
            collector.write_json(self.raw / "patch-report.json", report)
            with self.assertRaisesRegex(collector.ReleaseError, "Patch report"):
                self.collect()

    def test_collector_cli(self):
        self.assertEqual(collector.main(["--raw", str(self.raw), "--dist", str(self.dist),
                                         "--config", str(self.config), "--build-tools", str(self.tools)]), 0)


class PublisherTests(ReleaseFixture):
    def setUp(self):
        super().setUp()
        self.provenance["identityMode"] = "minimal"
        collector.write_json(self.raw / "provenance.json", self.provenance)
        collector.write_json(self.raw / "patch-report.json", {"mode": "minimal", "upstreamSha": "a" * 40})
        self.info = self.collect()

    def publish(self, gh, **kwargs):
        return publisher.publish(self.dist, "owner/project", github=gh, **kwargs)

    def test_only_minimal_identity_publishes(self):
        for mode in ("stable", "custom", None):
            info = dict(self.info, identityMode=mode)
            collector.write_json(self.dist / "build-info.json", info)
            collector.write_sums(self.dist)
            gh = FakeGitHub(self.baseline())
            with self.subTest(mode=mode), self.assertRaisesRegex(collector.ReleaseError, "identityMode=minimal"):
                self.publish(gh, publish_now=True)
            self.assertEqual(gh.calls, [])

    def test_default_preflight_has_no_mutations(self):
        gh = FakeGitHub(self.baseline())
        plan = self.publish(gh)
        self.assertFalse(plan["publish"])
        self.assertFalse(plan["promote"])
        self.assertEqual(plan["tag"], "v1.2.3")
        self.assertEqual(gh.mutations, [])

    def test_formal_tag_collision_preserves_everything(self):
        gh = FakeGitHub(self.baseline(), existing=True)
        with self.assertRaisesRegex(collector.ReleaseError, "--allow-replace"):
            self.publish(gh, publish_now=True)
        self.assertEqual(gh.mutations, [])

    def test_explicit_replacement_updates_same_release_and_tag_idempotently(self):
        gh = FakeGitHub(self.baseline(), existing=True)
        original = (self.dist / "update.json").read_bytes()
        for _ in range(2):
            plan = self.publish(gh, publish_now=True, allow_replace=True)
            self.assertEqual(plan["tag"], "v1.2.3")
            self.assertTrue(plan["replace"])
            self.assertEqual(gh.draft["id"], 99)
            self.assertFalse(gh.draft["draft"])
            self.assertEqual(gh.ref["object"]["sha"], self.provenance["configSha"])
            self.assertEqual(gh.uploaded["update.json"], original)
        self.assertFalse(any(method == "POST" and endpoint.endswith("/releases") for endpoint, method, _ in gh.calls))
        self.assertFalse(any("-quarry-" in endpoint for endpoint, _, _ in gh.calls))
        self.assertEqual((self.dist / "update.json").read_bytes(), original)
        backups = list((self.root / "dist.publish-backup" / "v1.2.3" / "assets").iterdir())
        self.assertEqual([p.name for p in backups], ["build-info.json"])
        for line in gh.uploaded["SHA256SUMS.txt"].decode().splitlines():
            checksum, name = line.split("  ")
            self.assertEqual(hashlib.sha256(gh.uploaded[name]).hexdigest(), checksum)
        calls = gh.mutations
        self.assertEqual(calls[0][2], {"draft": True})
        self.assertEqual(calls[1][1], "DELETE")
        self.assertEqual(calls[2][2], {"sha": self.provenance["configSha"], "force": True})

    def test_all_assets_uploaded_before_publication(self):
        gh = FakeGitHub(self.baseline())
        self.publish(gh, publish_now=True, promote=True)
        mutation_calls = gh.mutations
        self.assertEqual(mutation_calls[0][1], "POST")
        self.assertIs(mutation_calls[0][2]["draft"], True)
        self.assertEqual(mutation_calls[0][2]["target_commitish"], self.provenance["configSha"])
        self.assertEqual(mutation_calls[1][2], {"ref": "refs/tags/v1.2.3", "sha": self.provenance["configSha"]})
        self.assertEqual(mutation_calls[2][0], "upload")
        self.assertIs(mutation_calls[-1][2]["draft"], False)
        self.assertEqual(mutation_calls[-1][2]["make_latest"], "true")
        self.assertEqual(set(gh.uploaded), {p.name for p in self.dist.iterdir()})

    def test_older_and_equal_versions_nonlatest_but_not_promotable(self):
        for code in (20, 21):
            gh = FakeGitHub(self.baseline(code=code))
            self.publish(gh, publish_now=True)
            self.assertEqual(gh.draft["make_latest"], "false")
            gh = FakeGitHub(self.baseline(code=code))
            with self.assertRaisesRegex(collector.ReleaseError, "Latest promotion requires"):
                self.publish(gh, publish_now=True, promote=True)
            self.assertEqual(gh.mutations, [])

    def test_package_and_signer_mismatch_fail_even_nonlatest(self):
        for changes in ({"packageName": "other.app"}, {"signerSha256": "0" * 64}):
            gh = FakeGitHub(self.baseline(**changes))
            with self.assertRaises(collector.ReleaseError):
                self.publish(gh, publish_now=True)
            self.assertEqual(gh.mutations, [])

    def test_missing_latest_with_existing_releases_fails_closed(self):
        gh = FakeGitHub(releases_without_latest=True)
        with self.assertRaisesRegex(collector.ReleaseError, "no latest build-info baseline"):
            self.publish(gh, publish_now=True)
        self.assertEqual(gh.mutations, [])

    def test_missing_baseline_attachment_fails_closed(self):
        gh = FakeGitHub(self.baseline())
        original = gh.api
        def api(endpoint, **kwargs):
            if endpoint.endswith("/releases/latest"):
                return {"draft": False, "prerelease": False, "assets": []}
            return original(endpoint, **kwargs)
        gh.api = api
        with self.assertRaisesRegex(collector.ReleaseError, "missing a unique"):
            self.publish(gh, publish_now=True)
        self.assertEqual(gh.mutations, [])

    def test_bootstrap_promotes_only_explicitly(self):
        for promote in (False, True):
            gh = FakeGitHub()
            self.publish(gh, publish_now=True, promote=promote)
            self.assertEqual(gh.draft["make_latest"], "true" if promote else "false")

    def test_upload_failure_and_inventory_or_digest_mismatch_leave_draft(self):
        for attribute in ("upload_failure", "bad_inventory", "bad_digest"):
            gh = FakeGitHub(self.baseline())
            setattr(gh, attribute, True)
            with self.subTest(attribute=attribute), self.assertRaises(collector.ReleaseError):
                self.publish(gh, publish_now=True, promote=True)
            self.assertIs(gh.draft["draft"], True)
            self.assert_not_published(gh)

    def test_latest_rechecked_before_publish_prevents_observed_downgrade(self):
        gh = FakeGitHub(self.baseline())
        def advance(github):
            github.baseline["versionCode"] = 50
        gh.before_publish = advance
        with self.assertRaisesRegex(collector.ReleaseError, "Latest promotion requires"):
            self.publish(gh, publish_now=True, promote=True)
        self.assert_not_published(gh)
        self.assertTrue(gh.draft["draft"])

    def test_tampered_dist_unlisted_files_and_missing_assets_fail(self):
        apk = self.dist / "Quarry-v1.2.3-release.apk"
        original = apk.read_bytes()
        apk.write_bytes(b"tampered")
        gh = FakeGitHub(self.baseline())
        with self.assertRaisesRegex(collector.ReleaseError, "Checksum mismatch"):
            self.publish(gh)
        apk.write_bytes(original)
        extra = self.dist / "extra.txt"
        extra.touch()
        with self.assertRaisesRegex(collector.ReleaseError, "unlisted attachments"):
            self.publish(gh)
        extra.unlink()
        apk.unlink()
        with self.assertRaisesRegex(collector.ReleaseError, "Missing or nonregular"):
            self.publish(gh)
        self.assertEqual(gh.calls, [])

    def test_checksum_path_traversal(self):
        (self.dist / "SHA256SUMS.txt").write_text("0" * 64 + "  ../outside\n")
        with self.assertRaisesRegex(collector.ReleaseError, "Malformed"):
            self.publish(FakeGitHub())

    def test_repo_mismatch(self):
        with self.assertRaisesRegex(collector.ReleaseError, "differs"):
            publisher.publish(self.dist, "other/project", github=FakeGitHub())

    def test_canonical_release_tag_must_match_version_name(self):
        collector.write_json(self.dist / "build-info.json", dict(self.info, releaseTag="different"))
        collector.write_sums(self.dist)
        gh = FakeGitHub()
        with self.assertRaisesRegex(collector.ReleaseError, "releaseTag must equal"):
            self.publish(gh, publish_now=True)
        self.assertEqual(gh.calls, [])

    def test_same_version_equal_code_can_promote_compat_baseline(self):
        gh = FakeGitHub(self.baseline(code=20, versionName=self.version, identityMode="compat"), existing=True)
        self.publish(gh, publish_now=True, allow_replace=True, promote=True)
        self.assertEqual(gh.draft["tag_name"], self.version)
        self.assertEqual(gh.draft["make_latest"], "true")

    def test_replacement_identity_and_code_must_match_before_mutation(self):
        for changes in ({"packageName": "different.app"}, {"signerSha256": "0" * 64},
                        {"versionCode": 21}, {"versionName": "v9"}):
            gh = FakeGitHub(self.baseline(), existing=True)
            previous = json.loads(gh.asset_bytes[8])
            previous.update(changes)
            gh.asset_bytes[8] = json.dumps(previous).encode()
            with self.subTest(changes=changes), self.assertRaises(collector.ReleaseError):
                self.publish(gh, publish_now=True, allow_replace=True)
            self.assertEqual(gh.mutations, [])

    def test_commit_must_exist_before_mutations(self):
        gh = FakeGitHub(self.baseline(), existing=True)
        original = gh.api
        def api(endpoint, **kwargs):
            if "/git/commits/" in endpoint:
                raise collector.ReleaseError("HTTP 404 commit missing")
            return original(endpoint, **kwargs)
        gh.api = api
        with self.assertRaisesRegex(collector.ReleaseError, "commit missing"):
            self.publish(gh, publish_now=True, allow_replace=True)
        self.assertEqual(gh.mutations, [])

    def test_update_upload_interrupted_then_rerun_reuses_draft(self):
        gh = FakeGitHub(self.baseline(code=20, versionName=self.version), existing=True)
        gh.upload_failure = True
        with self.assertRaisesRegex(collector.ReleaseError, "upload failed"):
            self.publish(gh, publish_now=True, allow_replace=True, promote=True)
        self.assertTrue(gh.draft["draft"])
        self.assertEqual(gh.draft["assets"], [])
        gh.baseline = None  # Drafting Latest leaves no live baseline.
        gh.upload_failure = False
        self.publish(gh, publish_now=True, allow_replace=True, promote=True)
        self.assertFalse(gh.draft["draft"])
        self.assertEqual(gh.draft["id"], 99)
        self.assertFalse(any(m == "POST" and e.endswith("/releases") for e, m, _ in gh.calls))
        self.assertFalse(any(m == "DELETE" and "/releases/assets/" not in e for e, m, _ in gh.calls))

    def test_drafting_latest_holds_newer_baseline_against_downgrade(self):
        gh = FakeGitHub(self.baseline(code=30), existing=True)
        def reveal_old(github):
            if github.draft["draft"]:
                github.baseline = self.baseline(code=10)
        gh.before_publish = reveal_old
        # An older nonlatest update is permitted, but the saved high-water mark
        # prevents a later retry from promoting it after Latest disappears.
        self.publish(gh, publish_now=True, allow_replace=True)
        gh.baseline = None
        gh.draft["draft"] = True
        gh.draft["assets"] = []
        gh.before_publish = None
        mutations_before = len(gh.mutations)
        with self.assertRaisesRegex(collector.ReleaseError, "Latest promotion requires"):
            self.publish(gh, publish_now=True, allow_replace=True, promote=True)
        self.assertEqual(len(gh.mutations), mutations_before)

    def test_complete_draft_can_resume_without_backup(self):
        gh = FakeGitHub(self.baseline(), existing=True)
        gh.baseline = None
        gh.draft["draft"] = True
        self.publish(gh, publish_now=True, allow_replace=True, promote=True)
        self.assertFalse(gh.draft["draft"])

    def test_partial_draft_without_backup_fails_before_mutation(self):
        gh = FakeGitHub(self.baseline(), existing=True)
        gh.draft["draft"] = True
        gh.draft["assets"] = []
        with self.assertRaisesRegex(collector.ReleaseError, "restore --backup-dir"):
            self.publish(gh, publish_now=True, allow_replace=True)
        self.assertEqual(gh.mutations, [])

    def test_replacement_preflight_does_not_create_backup(self):
        gh = FakeGitHub(self.baseline(), existing=True)
        plan = self.publish(gh, allow_replace=True)
        self.assertEqual(gh.mutations, [])
        self.assertFalse(Path(plan["backupDir"]).exists())

    def test_cli_defaults_to_read_only_plan(self):
        with mock.patch.object(publisher, "publish", return_value={}) as publish:
            self.assertEqual(publisher.main(["--dist", str(self.dist), "--repo", "owner/project",
                                             "--allow-replace", "--backup-dir", str(self.root / "backup")]), 0)
        self.assertEqual(publish.call_args.args[2:5], (False, True, False))
        self.assertEqual(publish.call_args.kwargs["backup_dir"], self.root / "backup")

    def test_api_access_failure_never_creates_release(self):
        gh = FakeGitHub()
        gh.api = mock.Mock(side_effect=collector.ReleaseError("HTTP 403"))
        with self.assertRaisesRegex(collector.ReleaseError, "403"):
            self.publish(gh, publish_now=True)
        self.assertEqual(gh.mutations, [])


class GitHubTransportTests(unittest.TestCase):
    def response(self, code, body="{}", returncode=0, stderr=b""):
        return subprocess.CompletedProcess([], returncode,
            f"HTTP/2.0 {code} Message\r\nContent-Type: application/json\r\n\r\n{body}".encode(), stderr)

    def test_404_only_is_absence(self):
        for code in (401, 403, 429, 500):
            with self.subTest(code=code), mock.patch.object(publisher.subprocess, "run", return_value=self.response(code, returncode=1)):
                with self.assertRaisesRegex(collector.ReleaseError, str(code)):
                    publisher.GitHub().api("repos/owner/project/releases/latest", missing_ok=True)
        with mock.patch.object(publisher.subprocess, "run", return_value=self.response(404, returncode=1)):
            self.assertIsNone(publisher.GitHub().api("anything", missing_ok=True))
            with self.assertRaises(collector.ReleaseError):
                publisher.GitHub().api("anything")

    def test_network_failure_not_404(self):
        response = subprocess.CompletedProcess([], 1, b"", b"network timeout")
        with mock.patch.object(publisher.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(collector.ReleaseError, "no HTTP status"):
                publisher.GitHub().api("anything", missing_ok=True)

    def test_valid_json_and_post_payload(self):
        with mock.patch.object(publisher.subprocess, "run", return_value=self.response(201, '{"id": 7}')) as run:
            self.assertEqual(publisher.GitHub().api("anything", method="POST", payload={"draft": True}), {"id": 7})
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"draft": True})
            self.assertIn("--include", run.call_args.args[0])

    def test_invalid_json_is_fatal(self):
        with mock.patch.object(publisher.subprocess, "run", return_value=self.response(200, "not json")):
            with self.assertRaisesRegex(collector.ReleaseError, "Invalid GitHub API JSON"):
                publisher.GitHub().api("anything")

    def test_binary_asset_error_fatal(self):
        response = subprocess.CompletedProcess([], 1, b"not baseline", b"HTTP 403")
        with mock.patch.object(publisher.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(collector.ReleaseError, "download failed"):
                publisher.GitHub().api("asset", binary=True)


if __name__ == "__main__":
    unittest.main()
