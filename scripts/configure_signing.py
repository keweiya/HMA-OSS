#!/usr/bin/env python3
"""Write ephemeral Java properties; verify the persistent certificate before Gradle."""
import base64
import hashlib
import os
from pathlib import Path
import ssl
import subprocess
import sys
from apply_branding import properties

def escape(value):
    return ''.join('\\u%04x' % ord(c) if ord(c) > 127 else
                   {'\\':'\\\\', '\n':'\\n', '\r':'\\r', '=':'\\=', ':':'\\:', ' ':'\\ ', '#':'\\#', '!':'\\!'}.get(c,c)
                   for c in value)

def main():
    cfg = properties(Path(__file__).resolve().parent.parent/'branding.properties')
    for key in ('KEYSTORE_B64', 'STORE_PASSWORD', 'SIGN_ALIAS', 'SIGN_PASSWORD'):
        if not os.environ.get(key):
            raise RuntimeError(f'Missing signing secret: {key}')
    key = Path(os.environ['RUNNER_TEMP'])/'quarry.jks'
    fd = os.open(key, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(base64.b64decode(''.join(os.environ['KEYSTORE_B64'].split()), validate=True))
    pem = subprocess.check_output(['keytool','-exportcert','-rfc','-keystore',str(key),
                                  '-storepass:env','STORE_PASSWORD','-alias',os.environ['SIGN_ALIAS']], text=True)
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip())).hexdigest()
    if digest != cfg['signerSha256']:
        raise RuntimeError('Signing secret certificate differs from pinned release identity')
    values = {'officialBuild':'true', 'fileDir':str(key), 'storePassword':os.environ['STORE_PASSWORD'],
              'keyAlias':os.environ['SIGN_ALIAS'], 'keyPassword':os.environ['SIGN_PASSWORD']}
    target = Path(sys.argv[1])/'local.properties'
    fd = os.open(target, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(''.join(f'{k}={escape(v)}\n' for k,v in values.items()))
    print('Pinned signing certificate verified')

if __name__ == '__main__':
    main()
