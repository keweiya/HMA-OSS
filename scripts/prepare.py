#!/usr/bin/env python3
"""Resolve an immutable upstream revision without changing application sources."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

def gh_json(path):
    return json.loads(subprocess.check_output(['gh', 'api', path], text=True))

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--ref', default='')
    p.add_argument('--sha', default='', help='Pinned SHA resolved by launch workflow')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    ref = args.ref or gh_json('repos/frknkrc44/HMA-OSS/releases/latest')['tag_name']
    if not re.fullmatch(r'[A-Za-z0-9_./-]+', ref) or '..' in ref or ref.startswith('-'):
        raise ValueError('Invalid upstream ref')
    revision = gh_json('repos/frknkrc44/HMA-OSS/commits/' + ref)['sha']
    if not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('Invalid upstream commit SHA')
    if args.sha and args.sha != revision:
        raise ValueError('Upstream ref moved after version resolution; rerun launcher')
    data = {'upstreamRef': ref, 'upstreamSha': revision,
            'configSha': os.environ.get('GITHUB_SHA', ''),
            'buildRun': os.environ.get('GITHUB_RUN_ID', 'local'),
            'identityMode': os.environ.get('IDENTITY_MODE', 'compat')}
    args.output.write_text(json.dumps(data, indent=2) + '\n')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
            f.write(f'sha={revision}\nref={ref}\n')
    print(json.dumps(data, indent=2))

if __name__ == '__main__':
    main()
