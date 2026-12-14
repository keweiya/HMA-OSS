#!/usr/bin/env python3
"""Verify built APKs and publish a reproducible, checksummed release set."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import zipfile

root = Path(os.environ.get('GITHUB_WORKSPACE', '.')).resolve()
source, dist = root / 'source', root / 'dist'
dist.mkdir(exist_ok=True)
props = dict(line.split('=', 1) for line in (root / 'config/branding.properties').read_text().splitlines()
             if line.strip() and not line.lstrip().startswith('#') and '=' in line)
sdk = Path(os.environ.get('ANDROID_HOME') or os.environ['ANDROID_SDK_ROOT'])
tools = max((sdk / 'build-tools').iterdir(), key=lambda p: tuple(int(x) for x in re.findall(r'\d+', p.name)))
info = {'upstream': 'frknkrc44/HMA-OSS', 'upstreamRef': os.environ['UPSTREAM_REF'],
        'upstreamSha': os.environ['UPSTREAM_SHA'], 'packageName': props['appId'],
        'label': props['appLabel'], 'repository': os.environ['GITHUB_REPOSITORY'],
        'buildRun': os.environ['GITHUB_RUN_ID']}
signers = set()
for variant in ('release', 'debug'):
    apks = list((source / f'app/build/outputs/apk/{variant}').glob('*.apk'))
    assert len(apks) == 1, apks
    apk = apks[0]
    badging = subprocess.check_output([str(tools / 'aapt2'), 'dump', 'badging', str(apk)], text=True)
    assert f"package: name='{props['appId']}'" in badging, badging[:500]
    assert f"application-label:'{props['appLabel']}'" in badging
    code = int(re.search(r"versionCode='(\d+)'", badging)[1])
    version = re.search(r"versionName='([^']+)'", badging)[1]
    assert code >= int(props['minVersionCode']), code
    assert re.fullmatch(r'oss-\d+', version), version
    if 'versionName' in info:
        assert info['versionName'] == version and info['versionCode'] == code
    info.update(versionName=version, versionCode=code)
    cert = subprocess.check_output([str(tools / 'apksigner'), 'verify', '--print-certs-pem', str(apk)], text=True)
    # Hash the actual DER certificate, independent of apksigner text labels.
    import ssl
    certificates = re.findall(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', cert, re.S)
    assert certificates, f'No PEM certificate in apksigner output:\n{cert}'
    signers.update(hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() for pem in certificates)
    shutil.copy2(apk, dist / f'Quarry-{version}-{variant}.apk')
    modules = list((source / f'zygote/build/outputs/magisk/{variant}').glob('*.zip'))
    assert len(modules) == 1, modules
    with zipfile.ZipFile(modules[0]) as archive:
        module_props = archive.read('module.prop').decode()
        assert f"id={props['codename']}" in module_props, module_props
        assert archive.read('manager.apk') == apk.read_bytes(), 'Embedded manager APK mismatch'
    shutil.copy2(modules[0], dist / f'Quarry-{version}-{variant}.zip')
assert len(signers) == 1, 'APK signing identities differ'
info['signerSha256'] = signers.pop()
translators = list((source / 'app/build/generated').rglob('translators.json'))
if translators:
    shutil.copy2(translators[0], dist / 'translators.json')
(dist / 'build-info.json').write_text(json.dumps(info, indent=2) + '\n')
base = f"https://github.com/{info['repository']}/releases/download/{info['versionName']}"
update = {'version': info['versionName'], 'versionCode': info['versionCode'],
          'zipUrl': f"{base}/Quarry-{info['versionName']}-release.zip", 'changelog': f'{base}/RELEASE-NOTES.md'}
(dist / 'update.json').write_text(json.dumps(update, indent=2) + '\n')
(dist / 'RELEASE-NOTES.md').write_text(
    f"# Quarry {info['versionName']}\n\n"
    f"- Upstream: [{info['upstreamRef']}](https://github.com/{info['upstream']}/commit/{info['upstreamSha']})\n"
    f"- Package: `{info['packageName']}`\n- App label: `{info['label']}`\n"
    f"- Version code: `{info['versionCode']}`\n- Signing certificate SHA-256: `{info['signerSha256']}`\n\n"
    "Install the release ZIP as a Zygisk module; the matching manager APK is embedded. "
    "The standalone APK is also available. Debug packages are for troubleshooting.\n")
(dist / 'SHA256SUMS.txt').write_text(''.join(
    f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n'
    for p in sorted(dist.iterdir()) if p.is_file() and p.name != 'SHA256SUMS.txt'))
print(json.dumps(info, indent=2))
