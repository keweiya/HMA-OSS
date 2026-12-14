#!/usr/bin/env python3
"""Bounded branding patches. Minimal mode preserves upstream code namespaces.

Compatibility mode retains the published Java/AIDL identity until device migration
has been tested. Both modes leave upstream dependency/toolchain versions intact.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

UPSTREAM = 'org.frknkrc44.hma_oss'
ANDROID = '{http://schemas.android.com/apk/res/android}'
class PatchError(RuntimeError):
    pass

def properties(path):
    return {k.strip(): v.strip() for line in Path(path).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith('#') and '=' in line
            for k, v in [line.split('=', 1)]}

def replace(text, pattern, replacement, name, count=1):
    result, matches = re.subn(pattern, lambda m: replacement(m) if callable(replacement) else replacement, text)
    if matches != count:
        raise PatchError(f'{name}: expected {count} match(es), found {matches}; upstream structure changed')
    return result

def files(root):
    # Only tracked upstream files, never unrelated files or third-party submodules.
    names = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z'], text=True).split('\0')
    return [root / n for n in names if n and (root / n).is_file() and not n.startswith('external/')]

def snapshot(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files(root)}

def preflight(root, cfg, java):
    required = ['build.gradle.kts', 'app/build.gradle.kts', 'common/build.gradle.kts',
                'zygote/build.gradle.kts', 'app/src/main/AndroidManifest.xml',
                'app/src/main/res/values/strings.xml', 'gradlew']
    for name in required:
        if not (root / name).is_file():
            raise PatchError(f'preflight: required upstream file missing: {name}')
    build = (root / 'build.gradle.kts').read_text()
    requirements = set(re.findall(r'JavaVersion\.VERSION_(\d+)', build))
    for p in files(root):
        if p.suffix == '.kts':
            requirements.update(re.findall(r'jvmToolchain\(\s*(\d+)\s*\)', p.read_text()))
    if requirements and any(int(v) != int(java) for v in requirements):
        raise PatchError(f'preflight: configured JDK {java}, upstream declares {sorted(requirements)}; update toolchain setting')
    for key in ('appId', 'appLabel', 'codename', 'updateCheckApi', 'moduleUpdateJson'):
        if not cfg.get(key):
            raise PatchError(f'preflight: missing branding setting {key}')
    if not re.fullmatch(r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+', cfg['appId']):
        raise PatchError('preflight: invalid applicationId')
    if not re.fullmatch(r'[a-z][a-z0-9_]*', cfg['codename']):
        raise PatchError('preflight: invalid codename')

def patch_minimal(root, cfg):
    def edit(rel, transform):
        p = root / rel
        p.write_text(transform(p.read_text()))
    # Do not touch root appPackageName: it defines generated R/BuildConfig namespaces.
    edit('app/build.gradle.kts', lambda s: replace(s, r'(defaultConfig\s*\{)',
         lambda m: m[1] + f'\n        applicationId = "{cfg["appId"]}"', 'manager applicationId'))
    edit('common/build.gradle.kts', lambda s: replace(s,
         r'buildConfigField\(\s*"String"\s*,\s*"APP_PACKAGE_NAME"\s*,[^\n]+',
         f'buildConfigField("String", "APP_PACKAGE_NAME", "\\"{cfg["appId"]}\\"")', 'manager runtime package'))
    manifest = root / 'app/src/main/AndroidManifest.xml'
    text = manifest.read_text()
    # Keep launcher aliases stable across updates even though target classes stay upstream.
    text = re.sub(r'android:name="(\.MainActivityLauncher[^\"]*)"',
                  lambda m: f'android:name="{cfg["appId"]}{m[1]}"', text)
    manifest.write_text(text)
    ET.parse(manifest)
    return []

def patch_runtime(root, cfg):
    changes = []
    # These tokens are persisted runtime identities and must stay equal to old releases.
    pairs = [('hide_my_applist_', cfg['codename'] + '_state_'),
             ('hide_my_applist', cfg['codename'] + '_state'),
             ('hma_oss_zygisk', cfg['codename']), ('hmaoss.sh', cfg['codename'] + '.sh')]
    for p in files(root):
        rel = p.relative_to(root)
        if p.suffix not in ('.kt', '.java', '.sh') or not str(rel).startswith(('app/src/', 'common/src/', 'zygote/src/')):
            continue
        text = p.read_text()
        new = text
        for old, value in pairs:
            new = new.replace(old, value)
        if p.suffix == '.sh':
            # Only package tokens, not fully-qualified upstream activity class names.
            new = re.sub(re.escape(UPSTREAM) + r'(?![\w.])', cfg['appId'], new)
            # Existing module action component remains reachable through an alias below.
        new = new.replace('https://api.github.com/repos/frknkrc44/HMA-OSS/releases/latest', cfg['updateCheckApi'])
        if new != text:
            p.write_text(new); changes.append(str(rel))
    old = root / 'zygote/src/main/assets/hmaoss.sh'
    if old.exists():
        old.rename(old.with_name(cfg['codename'] + '.sh'))
    else:
        raise PatchError('boot script hmaoss.sh missing; upstream asset layout changed')
    z = root / 'zygote/build.gradle.kts'
    text = z.read_text()
    for key, value in [('id', cfg['codename']), ('updateJson', cfg['moduleUpdateJson'])]:
        text = replace(text, rf'(?m)^(\s*{key}\s*=\s*)"[^"\n]*"',
                       lambda m, v=value: m[1] + json.dumps(v), f'module {key}')
    # Display-only metadata is optional; archiveName is intentionally untouched.
    for key, value in [('author', cfg.get('author')), ('name', cfg.get('moduleName'))]:
        if value:
            text, n = re.subn(rf'(?m)^(\s*{key}\s*=\s*)"[^"\n]*"', lambda m: m[1] + json.dumps(value), text)
            if not n:
                print(f'warning: optional module metadata {key} not found', file=sys.stderr)
    z.write_text(text)
    return changes

def patch_label(root, cfg):
    p = root / 'app/src/main/res/values/strings.xml'
    text = p.read_text()
    from xml.sax.saxutils import escape
    text = replace(text, r'(<string\b[^>]*\bname=[\"\']app_name[\"\'][^>]*>).*?(</string>)',
                   lambda m: m[1] + escape(cfg['appLabel']) + m[2], 'app_name')
    p.write_text(text)
    ET.parse(p)

def alias_compatibility(root, cfg):
    p = root / 'app/src/main/AndroidManifest.xml'
    text = p.read_text()
    # Old action.sh / pinned shortcuts can still address the published MainActivity.
    alias = (f'        <activity-alias android:name="{cfg["appId"]}.ui.activity.MainActivity" '
             f'android:exported="true" android:targetActivity="{UPSTREAM}.ui.activity.MainActivity" />\n')
    pos = text.find('<activity-alias')
    if pos < 0:
        raise PatchError('manifest launcher aliases not found')
    p.write_text(text[:pos] + alias.strip() + '\n        ' + text[pos:])
    ET.parse(p)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--config', type=Path, default=Path(__file__).resolve().parent.parent / 'branding.properties')
    parser.add_argument('--mode', choices=['compat', 'minimal'], default='compat')
    parser.add_argument('--java', default='21')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    root = args.root.resolve(); cfg = properties(args.config)
    preflight(root, cfg, args.java)
    if args.preflight:
        print('upstream compatibility preflight PASS'); return
    if (root / '.quarry-patched').exists():
        raise PatchError('source already patched; use a pristine checkout')
    before = snapshot(root)
    if args.mode == 'compat':
        # Tested installed identity. Bounded legacy adapter is kept for migration.
        import legacy_branding
        b = legacy_branding.load_branding(args.config.resolve().parent)
        for p in files(root):
            if p.suffix not in ('.kt', '.java', '.aidl', '.kts', '.xml', '.sh', '.pro', '.cpp', '.h', '.c'):
                continue
            text = p.read_text(); new = text
            # No label/archive/author formatting-sensitive replacements here.
            for old, value in b.replacements():
                new = new.replace(old, value)
            if new != text:
                p.write_text(new)
        legacy_branding.move_package_dirs(root, b, False)
        # Runtime tokens are already converted; rename asset and edit metadata separately.
        legacy_branding.rename_assets(root, b, False)
        # Fail before compilation if critical runtime package replacement was missed.
        if cfg['appId'] not in (root/'build.gradle.kts').read_text():
            raise PatchError('compat application identity did not apply')
        z = root / 'zygote/build.gradle.kts'
        text = z.read_text()
        text = replace(text, r'(?m)^(\s*updateJson\s*=\s*)"[^"\n]*"', lambda m: m[1] + json.dumps(cfg['moduleUpdateJson']), 'module updateJson')
        z.write_text(text)
    else:
        patch_minimal(root, cfg)
        patch_runtime(root, cfg)
        alias_compatibility(root, cfg)
    patch_label(root, cfg)
    # Check runtime configuration semantically, not by Gradle source formatting.
    ET.parse(root / 'app/src/main/AndroidManifest.xml')
    labels = ET.parse(root / 'app/src/main/res/values/strings.xml')
    if not any(n.attrib.get('name') == 'app_name' and n.text == cfg['appLabel'] for n in labels.getroot()):
        raise PatchError('postcheck: app_name label mismatch')
    expected_namespace = UPSTREAM if args.mode == 'minimal' else cfg['appId']
    if not re.search(r'val\s+appPackageName\s*=\s*"' + re.escape(expected_namespace) + '"', (root/'build.gradle.kts').read_text()):
        raise PatchError('postcheck: upstream appPackageName configuration changed')
    module = (root/'zygote/build.gradle.kts').read_text()
    if not re.search(r'(?m)^\s*id\s*=\s*"' + re.escape(cfg['codename']) + '"', module):
        raise PatchError('postcheck: module id mismatch')
    for p in files(root):
        if p.suffix in ('.sh', '.kt', '.java') and str(p.relative_to(root)).startswith(('app/src/', 'common/src/', 'zygote/src/')):
            text = p.read_text()
            if any(token in text for token in ('hide_my_applist', 'hmaoss.sh', 'hma_oss_zygisk')):
                raise PatchError(f'postcheck: unconverted persisted runtime identity in {p.relative_to(root)}')
    overlay = Path(__file__).resolve().parent.parent / 'assets/icon'
    shutil.copytree(overlay, root / 'app/src/main/res', dirs_exist_ok=True)
    after = snapshot(root)
    status = subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain', '--untracked-files=all'], text=True)
    for line in status.splitlines():
        rel = line[3:]
        allowed = (rel == 'build.gradle.kts' or
                   rel in ('app/build.gradle.kts', 'common/build.gradle.kts', 'zygote/build.gradle.kts',
                           'app/proguard-rules.pro', 'common/proguard-rules.pro', 'zygote/proguard-rules.pro', 'stub/proguard-rules.pro') or
                   rel.startswith(('app/src/', 'common/src/', 'zygote/src/', 'stub/src/')))
        if not allowed:
            raise PatchError(f'patch modified non-allowlisted upstream path: {rel}')
    report = {'mode': args.mode, 'changedTrackedFiles': [p for p in before if before[p] != after.get(p)],
              'gitStatus': status.splitlines(), 'upstreamSha': subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True).strip(),
              'preserved': ['dependencies', 'gradle wrapper', 'version calculation', 'archive naming'],
              'deviceMigrationVerified': False if args.mode == 'minimal' else None}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    (root / '.quarry-patched').touch()
    print(f'{args.mode}: {len(report["changedTrackedFiles"])} tracked files changed; report: {args.report}')

if __name__ == '__main__':
    try:
        main()
    except (PatchError, OSError, subprocess.CalledProcessError) as exc:
        print(f'::error::{exc}', file=sys.stderr)
        sys.exit(1)
