#!/usr/bin/env python3
"""Publish a verified release set using authenticated GitHub CLI API calls.

Usage: publish_release.py --dist DIR --repo OWNER/REPO [--publish]
                          [--allow-replace] [--promote]
Default is a read-only preflight/JSON plan. --publish enables mutations.
Only identityMode=minimal is accepted, with exactly one canonical versionName
tag/release. --allow-replace updates that same release, including interrupted
drafts. Before changing assets, preserve old assets and the latest baseline in
--backup-dir (default: DIST.publish-backup/VERSION). Keep this directory across
CI runs. No release object is deleted.

Every publication is first a draft, uploads ALL checksum-listed attachments,
checks the server inventory/digests, then publishes. Failed uploads leave a draft
for recovery. Existing tags are force-updated to the verified configSha commit.
--promote allows increasing versionCode or the same code and versionName; older
codes never become Latest. A held baseline survives drafting Latest itself.
Only HTTP 404 means absence; permission/network/other API errors are fatal.
Serialize publishers in CI (e.g. GitHub Actions concurrency); the API has no
compare-and-swap latest pointer, so no client can prevent an external writer
racing the final mutation. A fresh latest check runs immediately before it.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote

# Both direct CLI execution and importlib-based tests work without installation.
try:
    from .collect_release import (ReleaseError, check_identity, digest, fingerprint,
                                 load_json, require, safe_token, validate_info,
                                 write_json, write_sums)
except ImportError:
    from collect_release import (ReleaseError, check_identity, digest, fingerprint,
                                 load_json, require, safe_token, validate_info,
                                 write_json, write_sums)


class GitHub:
    def api(self, endpoint, method="GET", payload=None, missing_ok=False, binary=False):
        command = ["gh", "api", endpoint, "--method", method]
        if binary:
            command += ["-H", "Accept: application/octet-stream"]
        else:
            command += ["--include", "-H", "Accept: application/vnd.github+json"]
        if payload is not None:
            command += ["--input", "-"]
        try:
            result = subprocess.run(command, input=json.dumps(payload).encode() if payload is not None else None,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        except OSError as exc:
            raise ReleaseError(f"GitHub CLI failed: {exc}") from exc
        if binary:
            require(result.returncode == 0, f"GitHub asset download failed: {result.stderr.decode(errors='replace')}")
            return result.stdout
        output = result.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
        match = re.match(r"HTTP/\S+\s+(\d{3})[^\n]*\n", output)
        require(match is not None, f"GitHub API returned no HTTP status for {endpoint}: {result.stderr.decode(errors='replace')}")
        status = int(match[1])
        if status == 404 and missing_ok:
            return None
        require(result.returncode == 0 and 200 <= status < 300,
                f"GitHub API {method} {endpoint} failed (HTTP {status}): {result.stderr.decode(errors='replace')}")
        _, separator, body = output.partition("\n\n")
        require(separator, f"Malformed GitHub API response for {endpoint}")
        if not body.strip():
            return None
        try:
            return json.loads(body)
        except ValueError as exc:
            raise ReleaseError(f"Invalid GitHub API JSON for {endpoint}") from exc

    def upload(self, repo, tag, paths):
        # No --clobber: even a draft's existing assets must not be replaced.
        command = ["gh", "release", "upload", tag, "--repo", repo] + [str(p) for p in paths]
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        except OSError as exc:
            raise ReleaseError(f"GitHub upload failed: {exc}") from exc
        require(result.returncode == 0, f"GitHub attachment upload failed; draft retained: {result.stderr.decode(errors='replace')}")


def verify_dist(dist):
    require(dist.is_dir(), f"Dist not found: {dist}")
    info = validate_info(load_json(dist / "build-info.json"))
    sums = dist / "SHA256SUMS.txt"
    entries = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._+-]*)", line)
        require(match is not None, f"Malformed SHA256SUMS entry: {line!r}")
        checksum, name = match.groups()
        safe_token(name, "asset filename")
        require(name not in entries and name != sums.name, f"Duplicate/self checksum entry: {name}")
        path = dist / name
        require(path.is_file() and not path.is_symlink(), f"Missing or nonregular attachment: {name}")
        require(digest(path) == checksum, f"Checksum mismatch: {name}")
        entries[name] = checksum
    required = {"build-info.json", "update.json", "RELEASE-NOTES.md", "provenance.json", "patch-report.json",
                f"Quarry-{info['versionName']}-release.apk", f"Quarry-{info['versionName']}-release.zip"}
    require(required <= entries.keys(), f"Release attachment(s) missing: {sorted(required - entries.keys())}")
    declared = info.get("artifacts")
    require(isinstance(declared, list) and len(declared) == len(set(declared))
            and set(declared) == entries.keys(), "build-info artifacts differ from SHA256SUMS")
    require({p.name for p in dist.iterdir()} == set(entries) | {sums.name}, "Dist contains unlisted attachments or directories")
    update = load_json(dist / "update.json")
    require(update.get("version") == info["versionName"] and update.get("versionCode") == info["versionCode"], "update.json version differs from build-info")
    safe_token(str(info.get("buildRun", "")), "buildRun")
    require(isinstance(info.get("repository"), str), "Missing build-info repository")
    expected = f"https://github.com/{info['repository']}/releases/download/{info['versionName']}"
    require(update.get("zipUrl") == f"{expected}/Quarry-{info['versionName']}-release.zip"
            and update.get("changelog") == f"{expected}/RELEASE-NOTES.md", "update.json points outside this release")
    return info, sorted(entries) + [sums.name]


def release_info(github, repo, release):
    assets = [a for a in release.get("assets", []) if a.get("name") == "build-info.json"]
    require(len(assets) == 1 and assets[0].get("id"), "Release is missing a unique build-info.json baseline")
    raw = github.api(f"repos/{repo}/releases/assets/{assets[0]['id']}", binary=True)
    try:
        info = validate_info(json.loads(raw))
    except (ValueError, TypeError) as exc:
        raise ReleaseError("Release build-info.json baseline is invalid JSON") from exc
    require(info.get("repository") == repo, "Release baseline repository mismatch")
    return info


def latest_baseline(github, repo, recovery=None, own_id=None):
    latest = github.api(f"repos/{repo}/releases/latest", missing_ok=True)
    if latest is not None:
        require(isinstance(latest, dict) and not latest.get("draft") and not latest.get("prerelease"),
                "Invalid GitHub latest release")
        live = release_info(github, repo, latest)
        if recovery is not None:
            check_identity(live, recovery)
            # Drafting Latest can reveal an older release; retain the high-water mark.
            if recovery["versionCode"] > live["versionCode"]:
                return recovery
        return live
    if recovery is not None:
        return recovery
    releases = github.api(f"repos/{repo}/releases?per_page=100")
    require(isinstance(releases, list), "GitHub releases response must be an array")
    require(not releases or (own_id is not None and all(r.get("id") == own_id and r.get("draft") is True
                                                       for r in releases)),
            "Existing releases but no latest build-info baseline; restore --backup-dir before publishing")
    return None


def promotion_check(info, baseline, promote):
    if baseline is not None:
        check_identity(info, baseline)
        if promote:
            require(info["versionCode"] > baseline["versionCode"] or
                    (info["versionCode"] == baseline["versionCode"] and
                     info["versionName"] == baseline["versionName"]),
                    f"Latest promotion requires higher versionCode or same versionName/code as {baseline['versionCode']}")


def same_version(info, previous):
    check_identity(info, previous)
    require(info["versionName"] == previous["versionName"] and info["versionCode"] == previous["versionCode"],
            "Existing versionName/versionCode differs from replacement")


def publish(dist, repo, publish_now=False, allow_replace=False, promote=False, github=None, backup_dir=None):
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "Expected --repo OWNER/REPO")
    dist = Path(dist).resolve()
    info, names = verify_dist(dist)
    require(info.get("identityMode") == "minimal", "Formal publication requires identityMode=minimal")
    require(isinstance(info.get("configSha"), str) and re.fullmatch(r"[0-9a-fA-F]{40}", info["configSha"]),
            "configSha must be the full 40-hex build repository commit SHA")
    require(info["repository"] == repo, "--repo differs from build-info repository")
    tag = safe_token(info["versionName"])
    require(info.get("releaseTag", tag) == tag, "build-info releaseTag must equal versionName")
    backup = Path(backup_dir).resolve() if backup_dir else dist.with_name(dist.name + ".publish-backup") / tag
    require(backup != dist and dist not in backup.parents, "Backup directory must be outside dist")
    state_path = backup / "state.json"
    state = load_json(state_path) if state_path.exists() else None
    if state is not None:
        require(state.get("repository") == repo and state.get("tag") == tag, "Backup repository/tag mismatch")
        same_version(info, state["info"])
        if state.get("baseline") is not None:
            validate_info(state["baseline"])
            require(state["baseline"].get("repository") == repo, "Backup baseline repository mismatch")
    github = github or GitHub()
    prefix = f"repos/{repo}"
    github.api(prefix)
    commit = github.api(f"{prefix}/git/commits/{info['configSha']}")
    require(isinstance(commit, dict) and commit.get("sha", "").lower() == info["configSha"].lower(),
            "configSha commit is missing or mismatched")
    endpoint = f"{prefix}/releases/tags/{quote(tag, safe='')}"
    ref_endpoint = f"{prefix}/git/ref/tags/{quote(tag, safe='')}"
    existing = github.api(endpoint, missing_ok=True)
    ref = github.api(ref_endpoint, missing_ok=True)
    require(allow_replace or (existing is None and ref is None),
            f"Tag {tag!r} already exists; use --allow-replace to update the same canonical release")
    if existing is not None:
        require(existing.get("id") and existing.get("tag_name") == tag, "Invalid canonical release")
        if state is not None:
            require(state.get("releaseId") == existing["id"], "Backup release ID mismatch")
        has_info = any(a.get("name") == "build-info.json" for a in existing.get("assets", []))
        if has_info:
            same_version(info, release_info(github, repo, existing))
        else:
            require(existing.get("draft") is True and state is not None,
                    "Existing release missing build-info; restore --backup-dir for draft recovery")
    recovery = state.get("baseline") if state else None
    baseline = latest_baseline(github, repo, recovery, existing.get("id") if existing else None)
    # A complete interrupted draft itself supplies identity/version when no Latest exists.
    if baseline is None and existing is not None:
        baseline = release_info(github, repo, existing) if state is None else state["info"]
    promotion_check(info, baseline, promote)
    plan = {"repository": repo, "tag": tag, "publish": publish_now, "promote": promote,
            "replace": existing is not None, "backupDir": str(backup), "attachments": names}
    if not publish_now:
        return plan
    with tempfile.TemporaryDirectory(prefix="quarry-publish-") as directory:
        stage = Path(directory)
        for name in names:
            shutil.copy2(dist / name, stage / name)
        # Validate the immutable upload snapshot before any remote mutation.
        verify_dist(stage)
        current = github.api(endpoint, missing_ok=True)
        require(current == existing, "Release changed during preflight; no changes made")
        require(github.api(ref_endpoint, missing_ok=True) == ref, "Tag changed during preflight; no changes made")
        if existing is not None:
            backup.mkdir(parents=True, exist_ok=True)
            if state is None:
                assets_dir = backup / "assets"
                assets_dir.mkdir(exist_ok=True)
                for asset in existing.get("assets", []):
                    name = safe_token(asset.get("name"), "backup asset filename")
                    require(asset.get("id"), "Existing asset missing ID")
                    data = github.api(f"{prefix}/releases/assets/{asset['id']}", binary=True)
                    require(len(data) == asset.get("size"), f"Backup size mismatch: {name}")
                    (assets_dir / name).write_bytes(data)
                    if asset.get("digest"):
                        require(asset["digest"] == f"sha256:{digest(assets_dir / name)}", f"Backup digest mismatch: {name}")
                state = {"repository": repo, "tag": tag, "releaseId": existing["id"],
                         "info": info, "baseline": baseline, "release": existing}
            # Refresh the held high-water mark on every attempt, including retries.
            state["baseline"] = baseline
            write_json(state_path, state)
            # Keep the baseline on disk BEFORE Latest becomes a draft.
            draft = github.api(f"{prefix}/releases/{existing['id']}", method="PATCH", payload={"draft": True})
        else:
            draft = github.api(f"{prefix}/releases", method="POST", payload={
                "tag_name": tag, "target_commitish": info["configSha"], "name": f"Quarry {tag}",
                "body": (stage / "RELEASE-NOTES.md").read_text(encoding="utf-8"),
                "draft": True, "prerelease": False, "make_latest": "false"})
            require(isinstance(draft, dict) and draft.get("id"), "GitHub did not return draft release")
            backup.mkdir(parents=True, exist_ok=True)
            write_json(state_path, {"repository": repo, "tag": tag, "releaseId": draft["id"],
                                    "info": info, "baseline": baseline})
        require(isinstance(draft, dict) and draft.get("id") and draft.get("draft") is True,
                "GitHub did not confirm draft release")
        release_id = draft["id"]
        # No delete-release API: only assets of this already-drafted canonical ID.
        for asset in draft.get("assets", []):
            require(asset.get("id"), "Existing asset missing ID; draft retained")
            github.api(f"{prefix}/releases/assets/{asset['id']}", method="DELETE")
        if ref is not None:
            github.api(f"{prefix}/git/refs/tags/{quote(tag, safe='')}", method="PATCH",
                       payload={"sha": info["configSha"], "force": True})
        else:
            # Draft creation need not create a Git ref until publication.
            github.api(f"{prefix}/git/refs", method="POST", payload={"ref": f"refs/tags/{tag}", "sha": info["configSha"]})
        github.upload(repo, tag, [stage / name for name in names])
        uploaded = github.api(f"{prefix}/releases/{release_id}")
        require(uploaded.get("draft") is True and uploaded.get("tag_name") == tag,
                "Staging release changed while uploading; draft retained")
        assets = uploaded.get("assets", [])
        expected_sizes = {name: (stage / name).stat().st_size for name in names}
        actual_sizes = {a.get("name"): a.get("size") for a in assets if a.get("state") == "uploaded"}
        require(len(assets) == len(names) and actual_sizes == expected_sizes,
                "Draft attachment inventory/size mismatch; draft retained")
        for asset in assets:
            if asset.get("digest") is not None:
                require(asset["digest"] == f"sha256:{digest(stage / asset['name'])}",
                        f"GitHub digest mismatch: {asset['name']}; draft retained")
        fresh_baseline = latest_baseline(github, repo, baseline, release_id)
        promotion_check(info, fresh_baseline, promote)
        result = github.api(f"{prefix}/releases/{release_id}", method="PATCH", payload={
            "draft": False, "prerelease": False, "name": f"Quarry {tag}",
            "body": (stage / "RELEASE-NOTES.md").read_text(encoding="utf-8"),
            "make_latest": "true" if promote else "false"})
        require(isinstance(result, dict) and result.get("draft") is False,
                "GitHub did not confirm release publication; inspect the draft")
        plan["url"] = result.get("html_url", f"https://github.com/{repo}/releases/tag/{tag}")
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--publish", action="store_true", help="perform mutations; default only prints a read-only plan")
    parser.add_argument("--allow-replace", action="store_true", help="update the existing canonical tag/release in place")
    parser.add_argument("--promote", action="store_true", help="request Latest with identity and non-regressing versionCode checks")
    parser.add_argument("--backup-dir", type=Path, help="persistent recovery directory; retain across CI runs")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(publish(args.dist, args.repo, args.publish, args.allow_replace, args.promote, backup_dir=args.backup_dir), indent=2))
        return 0
    except (ReleaseError, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
