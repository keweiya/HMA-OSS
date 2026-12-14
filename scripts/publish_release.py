#!/usr/bin/env python3
"""Publish a verified release set using authenticated GitHub CLI API calls.

Usage: publish_release.py --dist DIR --repo OWNER/REPO [--publish]
                          [--allow-replace] [--promote]
Default is a read-only preflight/JSON plan. --publish enables mutations.
The normal tag is versionName. Existing tags/releases are never overwritten:
without --allow-replace the command fails and recommends CI test artifacts;
with it, a NEW versionName-quarry-buildRun revision tag is used. A collision
on that revision also fails. Existing published assets remain untouched.

Every publication is first a draft, uploads ALL checksum-listed attachments,
checks the server asset inventory, then publishes. Failed uploads leave a draft
for inspection (never auto-delete an existing release). All releases explicitly
use make_latest=false unless --promote passes the live latest identity and
strictly increasing versionCode checks. Older builds may publish as nonlatest.
Missing/unreadable build-info on an existing latest, or existing releases with
no latest baseline, fail closed. Only an HTTP 404 is absence; 403/network/other
API errors are fatal. --promote bootstraps a repository with no releases.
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


def latest_baseline(github, repo):
    prefix = f"repos/{repo}"
    latest = github.api(f"{prefix}/releases/latest", missing_ok=True)
    if latest is None:
        releases = github.api(f"{prefix}/releases?per_page=1")
        require(isinstance(releases, list), "GitHub releases response must be an array")
        require(not releases, "Existing releases but no latest build-info baseline; repair latest/baseline before publishing")
        return None
    require(isinstance(latest, dict) and not latest.get("draft") and not latest.get("prerelease"), "Invalid GitHub latest release")
    assets = [a for a in latest.get("assets", []) if a.get("name") == "build-info.json"]
    require(len(assets) == 1 and assets[0].get("id"), "Latest release is missing a unique build-info.json baseline")
    raw = github.api(f"{prefix}/releases/assets/{assets[0]['id']}", binary=True)
    try:
        info = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ReleaseError("Latest build-info.json baseline is invalid JSON") from exc
    validate_info(info)
    require(info.get("repository") == repo, "Latest baseline repository mismatch")
    return info


def promotion_check(info, baseline, promote):
    if baseline is not None:
        # All formal releases share installed identity, including older nonlatest ones.
        check_identity(info, baseline)
        if promote:
            require(info["versionCode"] > baseline["versionCode"],
                    f"Latest promotion requires versionCode > {baseline['versionCode']}; got {info['versionCode']}")


def release_tag(github, repo, info, allow_replace):
    tag = safe_token(info["versionName"])
    existing = github.api(f"repos/{repo}/releases/tags/{quote(tag, safe='')}", missing_ok=True)
    # A bare Git tag is protected too, even if no release object exists.
    ref = github.api(f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}", missing_ok=True)
    if existing is not None or ref is not None:
        require(allow_replace,
                f"Tag {tag!r} already exists; no assets were changed. Use CI test artifacts, "
                "or --allow-replace to publish a NEW revision tag (never overwrite the original).")
        tag = safe_token(f"{tag}-quarry-{info['buildRun']}", "revision tag")
        require(github.api(f"repos/{repo}/releases/tags/{quote(tag, safe='')}", missing_ok=True) is None
                and github.api(f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}", missing_ok=True) is None,
                f"Revision tag {tag!r} already exists; use a new buildRun/test artifact")
    return tag


def publish(dist, repo, publish_now=False, allow_replace=False, promote=False, github=None):
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "Expected --repo OWNER/REPO")
    dist = Path(dist).resolve()
    info, names = verify_dist(dist)
    require(info.get("identityMode") != "minimal", "identityMode=minimal is artifact-only; formal publication is disabled")
    require(isinstance(info.get("configSha"), str) and re.fullmatch(r"[0-9a-fA-F]{40}", info["configSha"]),
            "configSha must be the full 40-hex build repository commit SHA")
    require(info["repository"] == repo, "--repo differs from build-info repository")
    github = github or GitHub()
    # Verify repository access first: permission/network failures never mean absent.
    github.api(f"repos/{repo}")
    tag = release_tag(github, repo, info, allow_replace)
    baseline = latest_baseline(github, repo)
    promotion_check(info, baseline, promote)
    plan = {"repository": repo, "tag": tag, "publish": publish_now, "promote": promote,
            "revision": tag != info["versionName"], "attachments": names}
    if not publish_now:
        return plan
    with tempfile.TemporaryDirectory(prefix="quarry-publish-") as directory:
        stage = Path(directory)
        for name in names:
            shutil.copy2(dist / name, stage / name)
        if tag != info["versionName"]:
            update = load_json(stage / "update.json")
            base = f"https://github.com/{repo}/releases/download/{tag}"
            update["zipUrl"] = f"{base}/Quarry-{info['versionName']}-release.zip"
            update["changelog"] = f"{base}/RELEASE-NOTES.md"
            write_json(stage / "update.json", update)
        published_info = dict(info, releaseTag=tag)
        write_json(stage / "build-info.json", published_info)
        write_sums(stage)
        # Recheck tag just before creation; an API conflict leaves original intact.
        require(github.api(f"repos/{repo}/releases/tags/{quote(tag, safe='')}", missing_ok=True) is None
                and github.api(f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}", missing_ok=True) is None,
                f"Tag {tag!r} appeared during preflight; no changes made")
        draft = github.api(f"repos/{repo}/releases", method="POST", payload={
            "tag_name": tag, "target_commitish": info["configSha"], "name": f"Quarry {info['versionName']}",
            "body": (stage / "RELEASE-NOTES.md").read_text(encoding="utf-8"),
            "draft": True, "prerelease": False, "make_latest": "false"})
        require(isinstance(draft, dict) and draft.get("id") and draft.get("draft") is True,
                "GitHub did not return the newly created draft release")
        release_id = draft["id"]
        github.upload(repo, tag, [stage / name for name in names])
        uploaded = github.api(f"repos/{repo}/releases/{release_id}")
        require(uploaded.get("draft") is True and uploaded.get("tag_name") == tag,
                "Staging release changed while uploading; left untouched")
        assets = uploaded.get("assets", [])
        expected_sizes = {name: (stage / name).stat().st_size for name in names}
        actual_sizes = {asset.get("name"): asset.get("size") for asset in assets if asset.get("state") == "uploaded"}
        require(len(assets) == len(names) and actual_sizes == expected_sizes,
                "Draft attachment inventory/size mismatch; draft retained")
        for asset in assets:
            server_digest = asset.get("digest")
            if server_digest is not None:
                require(server_digest == f"sha256:{digest(stage / asset['name'])}",
                        f"GitHub digest mismatch: {asset['name']}; draft retained")
        # Our first draft makes releases nonempty in a bootstrap repository. If
        # preflight had no baseline, ignore precisely this own draft, nothing else.
        if baseline is None:
            latest = github.api(f"repos/{repo}/releases/latest", missing_ok=True)
            if latest is None:
                releases = github.api(f"repos/{repo}/releases?per_page=100")
                require(isinstance(releases, list) and len(releases) == 1
                        and releases[0].get("id") == release_id and releases[0].get("draft") is True,
                        "Releases changed during bootstrap; draft retained")
                fresh_baseline = None
            else:
                fresh_baseline = latest_baseline(github, repo)
        else:
            fresh_baseline = latest_baseline(github, repo)
            require(fresh_baseline is not None, "Latest baseline disappeared; draft retained")
        promotion_check(info, fresh_baseline, promote)
        result = github.api(f"repos/{repo}/releases/{release_id}", method="PATCH", payload={
            "draft": False, "prerelease": False, "make_latest": "true" if promote else "false"})
        require(isinstance(result, dict) and result.get("draft") is False,
                "GitHub did not confirm release publication; inspect the draft")
        plan["url"] = result.get("html_url", f"https://github.com/{repo}/releases/tag/{tag}")
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--publish", action="store_true", help="perform mutations; default only prints a read-only plan")
    parser.add_argument("--allow-replace", action="store_true", help="publish a NEW revision tag, never overwrite old assets")
    parser.add_argument("--promote", action="store_true", help="explicitly request latest, gated by identity and strictly higher code")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(publish(args.dist, args.repo, args.publish, args.allow_replace, args.promote), indent=2))
        return 0
    except (ReleaseError, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
