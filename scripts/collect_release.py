#!/usr/bin/env python3
"""Collect and verify build-job artifacts (no publication or network access).

Usage: collect_release.py --raw DIR --dist DIR --config PATH [--baseline PATH]
                         [--include-debug] [--build-tools SDK_BUILD_TOOLS_DIR]
Config is JSON or key=value properties; required keys: appId, appLabel,
codename, repo (owner/name), moduleUpdateJson, signerSha256 (pinned DER SHA256).
Optional minVersionCode defaults to 1. APK versionName is a filename-safe token,
not restricted to an oss-N scheme. --baseline is latest's build-info.json; it
checks identity, not ordering (older versions may be collected for nonlatest).
Dist must be absent or empty; validation completes before any output is copied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import zipfile

ABIS = ("armeabi-v7a", "arm64-v8a", "x86", "x86_64")


class ReleaseError(ValueError):
    """An actionable release validation failure."""


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def safe_token(value, field="versionName"):
    require(isinstance(value, str) and len(value) <= 128
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", value)
            and ".." not in value, f"Unsafe {field}: {value!r}")
    return value


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def fingerprint(value):
    require(isinstance(value, str), "signerSha256 must be a SHA-256 string")
    value = value.replace(":", "").lower()
    require(re.fullmatch(r"[0-9a-f]{64}", value), "signerSha256 must contain 64 hex digits")
    return value


def properties(text):
    result = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "!")):
            continue
        require("=" in line, f"Invalid property: {line!r}")
        key, value = line.split("=", 1)
        key = key.strip()
        require(key not in result, f"Duplicate property: {key}")
        result[key] = value.strip()
    return result


def load_json(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    require(isinstance(value, dict), f"Expected JSON object: {path}")
    return value


def load_config(path):
    text = Path(path).read_text(encoding="utf-8")
    values = json.loads(text) if text.lstrip().startswith("{") else properties(text)
    require(isinstance(values, dict), "Configuration must be an object")
    for key in ("appId", "appLabel", "codename", "repo", "moduleUpdateJson", "signerSha256"):
        require(isinstance(values.get(key), str) and values[key].strip(), f"Missing config key: {key}")
    values["signerSha256"] = fingerprint(values["signerSha256"])
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", values["repo"]), "Invalid repo")
    require(str(values.get("minVersionCode", "1")).isdigit(), "Invalid minVersionCode")
    return values


def validate_info(info):
    require(isinstance(info, dict), "build-info must be an object")
    safe_token(info.get("versionName"))
    require(type(info.get("versionCode")) is int and info["versionCode"] > 0,
            "versionCode must be a positive integer")
    require(isinstance(info.get("packageName"), str) and info["packageName"], "Missing packageName")
    fingerprint(info.get("signerSha256"))
    return info


def check_identity(info, baseline):
    validate_info(baseline)
    require(info["packageName"] == baseline["packageName"], "Package differs from latest baseline")
    require(fingerprint(info["signerSha256"]) == fingerprint(baseline["signerSha256"]),
            "Signing certificate differs from latest baseline")


def build_tools(explicit=None):
    if explicit:
        tools = Path(explicit)
    else:
        sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
        require(sdk, "Set ANDROID_HOME/ANDROID_SDK_ROOT or pass --build-tools")
        base = Path(sdk) / "build-tools"
        choices = [p for p in base.iterdir() if p.is_dir()
                   and re.fullmatch(r"\d+(?:\.\d+)*", p.name)
                   and all((p / name).is_file() for name in ("aapt2", "apksigner"))]
        require(choices, f"No complete stable Android build-tools found in {base}")
        tools = max(choices, key=lambda p: tuple(map(int, p.name.split("."))))
    for name in ("aapt2", "apksigner"):
        require((tools / name).is_file(), f"Missing build tool: {tools / name}")
    return tools


def tool_output(command):
    try:
        return subprocess.check_output(list(map(str, command)), text=True, stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as exc:
        raise ReleaseError(f"Tool failed ({exc.returncode}): {command[0]}\n{exc.output}") from exc


def one_artifact(raw, relative, extension):
    paths = sorted((raw / relative).glob(f"*.{extension}"))
    require(len(paths) == 1, f"Expected exactly one {extension} in {relative}; found {len(paths)}")
    require(paths[0].is_file() and not paths[0].is_symlink(), f"Not a regular artifact: {paths[0]}")
    return paths[0]


def inspect_apk(apk, tools, config):
    badging = tool_output([tools / "aapt2", "dump", "badging", apk])
    package = re.search(r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'", badging, re.M)
    label = re.search(r"^application-label:'([^']*)'", badging, re.M)
    require(package and label, f"Incomplete aapt2 metadata: {apk}")
    app_id, code, version = package.groups()
    require(app_id == config["appId"], f"APK package mismatch: {app_id}")
    require(label[1] == config["appLabel"], f"APK label mismatch: {label[1]}")
    require(int(code) >= int(config.get("minVersionCode", 1)), "APK versionCode below configured minimum")
    safe_token(version)
    certs = tool_output([tools / "apksigner", "verify", "--print-certs-pem", apk])
    # Verify exit status first, then hash actual DER; textual digest labels are not trusted.
    pems = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", certs, re.S)
    require(pems, "apksigner returned no PEM signing certificate")
    signers = {hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() for pem in pems}
    require(signers == {config["signerSha256"]}, "APK signing certificate does not match pinned signerSha256")
    return {"versionName": version, "versionCode": int(code), "packageName": app_id,
            "label": label[1], "signerSha256": config["signerSha256"]}


def inspect_module(module, apk, info, config):
    with zipfile.ZipFile(module) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "Module contains duplicate ZIP members")
        require("module.prop" in names and "manager.apk" in names, "Module metadata or manager.apk missing")
        props = properties(archive.read("module.prop").decode("utf-8"))
        expected = {"id": config["codename"], "version": info["versionName"],
                    "versionCode": str(info["versionCode"]), "updateJson": config["moduleUpdateJson"]}
        for key, value in expected.items():
            require(props.get(key) == value, f"Module {key} mismatch: expected {value!r}, got {props.get(key)!r}")
        require(archive.read("manager.apk") == apk.read_bytes(), "Embedded manager.apk differs from verified APK")
        for abi in ABIS:
            name = f"zygisk/{abi}.so"
            require(name in names and archive.getinfo(name).file_size > 0, f"Module missing ABI: {abi}")


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_sums(dist):
    (dist / "SHA256SUMS.txt").write_text("".join(
        f"{digest(path)}  {path.name}\n" for path in sorted(dist.iterdir())
        if path.is_file() and path.name != "SHA256SUMS.txt"), encoding="utf-8")


def collect(raw, dist, config_path, baseline=None, include_debug=False, tools_path=None):
    raw, dist = Path(raw).resolve(), Path(dist).resolve()
    require(raw.is_dir(), f"Raw artifact directory not found: {raw}")
    require(not dist.exists() or (dist.is_dir() and not any(dist.iterdir())), "Dist must be absent or empty (avoid stale artifacts)")
    require(dist != raw and raw not in dist.parents and dist not in raw.parents, "Raw and dist directories must be separate")
    config = load_config(config_path)
    provenance = load_json(raw / "provenance.json")
    for key in ("upstreamRef", "upstreamSha", "configSha", "buildRun", "identityMode"):
        require(isinstance(provenance.get(key), (str, int)) and str(provenance[key]).strip(), f"Missing provenance field: {key}")
    safe_token(str(provenance["buildRun"]), "buildRun")
    report = load_json(raw / "patch-report.json")
    require(report.get("mode") == provenance["identityMode"], "Patch report mode differs from provenance identityMode")
    require(report.get("upstreamSha") == provenance["upstreamSha"], "Patch report upstreamSha differs from provenance")
    tools = build_tools(tools_path)
    artifacts = []
    info = None
    variants = ["release", "debug"] if include_debug else ["release"]
    for variant in variants:
        apk = one_artifact(raw, f"app/build/outputs/apk/{variant}", "apk")
        module = one_artifact(raw, f"zygote/build/outputs/magisk/{variant}", "zip")
        current = inspect_apk(apk, tools, config)
        require(info is None or current == info, "Release/debug APK identities or versions differ")
        inspect_module(module, apk, current, config)
        info = current
        for source, extension in ((apk, "apk"), (module, "zip")):
            artifacts.append((source, f"Quarry-{current['versionName']}-{variant}.{extension}"))
    info.update({key: provenance[key] for key in ("upstreamRef", "upstreamSha", "configSha", "buildRun", "identityMode")})
    info.update(schemaVersion=1, repository=config["repo"], moduleId=config["codename"],
                moduleUpdateJson=config["moduleUpdateJson"], variants=variants)
    if baseline:
        base_info = load_json(baseline)
        check_identity(info, base_info)
        info["baseline"] = {k: base_info[k] for k in ("versionName", "versionCode", "packageName", "signerSha256")}
    base = f"https://github.com/{config['repo']}/releases/download/{info['versionName']}"
    update = {"version": info["versionName"], "versionCode": info["versionCode"],
              "zipUrl": f"{base}/Quarry-{info['versionName']}-release.zip", "changelog": f"{base}/RELEASE-NOTES.md"}
    info["artifacts"] = sorted([name for _, name in artifacts] + ["build-info.json", "update.json", "RELEASE-NOTES.md", "provenance.json", "patch-report.json"])
    dist.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".quarry-collect-", dir=dist.parent) as temporary:
        stage = Path(temporary)
        for source, name in artifacts:
            shutil.copy2(source, stage / name)
        for name in ("provenance.json", "patch-report.json"):
            shutil.copy2(raw / name, stage / name)
        write_json(stage / "build-info.json", info)
        write_json(stage / "update.json", update)
        (stage / "RELEASE-NOTES.md").write_text(
            f"# Quarry {info['versionName']}\n\n"
            f"- Upstream ref: `{info['upstreamRef']}`\n- Upstream SHA: `{info['upstreamSha']}`\n"
            f"- Config SHA: `{info['configSha']}`\n- Build run: `{info['buildRun']}`\n"
            f"- Identity mode: `{info['identityMode']}`\n- Package: `{info['packageName']}`\n"
            f"- Label: `{info['label']}`\n- Version code: `{info['versionCode']}`\n"
            f"- Signing certificate SHA-256: `{info['signerSha256']}`\n\n"
            "Install the release ZIP as a Zygisk module; its embedded manager matches the standalone APK.\n"
            "Debug artifacts, when included, are for troubleshooting.\n", encoding="utf-8")
        write_sums(stage)
        if dist.exists():
            dist.rmdir()
        stage.rename(dist)
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("raw", "dist", "config"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--include-debug", action="store_true")
    parser.add_argument("--build-tools", type=Path)
    args = parser.parse_args(argv)
    try:
        info = collect(args.raw, args.dist, args.config, args.baseline, args.include_debug, args.build_tools)
        print(json.dumps(info, indent=2))
        return 0
    except (ReleaseError, OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
