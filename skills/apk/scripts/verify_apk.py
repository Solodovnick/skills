#!/usr/bin/env python3
"""Check a signed APK with Android Build Tools and optionally verify bundled assets."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zipfile import BadZipFile, ZipFile


def digest(stream):
    value = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        value.update(chunk)
    return value.hexdigest()


def tool(*args):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or f'{args[0]} failed')
    return result.stdout


def check_assets(apk, directory, exact):
    if not directory.is_dir():
        raise ValueError(f'Missing assets directory: {directory}')
    files = {p.relative_to(directory).as_posix(): p for p in directory.rglob('*') if p.is_file()}
    with ZipFile(apk) as z:
        counts = Counter(i.filename[7:] for i in z.infolist()
                         if i.filename.startswith('assets/') and not i.is_dir())
        duplicates = sorted(n for n, count in counts.items() if count > 1)
        if duplicates:
            raise ValueError(f'Duplicate APK assets: {duplicates[:8]}')
        extra = counts.keys() - files.keys()
        missing = files.keys() - counts.keys()
        if missing or (exact and extra):
            raise ValueError(f'Missing assets: {sorted(missing)[:8]}. Extra assets: {sorted(extra)[:8]}')
        for name, path in files.items():
            with path.open('rb') as src, z.open('assets/' + name) as bundled:
                if digest(src) != digest(bundled):
                    raise ValueError(f'Asset differs: {name}')
    return {'matched': len(files), 'additional': len(extra)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('apk', type=Path)
    parser.add_argument('--package', help='Expected application ID')
    parser.add_argument('--label', help='Expected default application label')
    parser.add_argument('--sha256', help='Expected APK SHA-256')
    parser.add_argument('--cert-sha256', help='Expected sole signer certificate SHA-256')
    parser.add_argument('--assets-dir', type=Path, help='Compare files to assets/ inside the APK')
    parser.add_argument('--exact-assets', action='store_true', help='Also reject additional packaged assets')
    parser.add_argument('--aapt', default=os.environ.get('AAPT', 'aapt'))
    parser.add_argument('--apksigner', default=os.environ.get('APKSIGNER', 'apksigner'))
    args = parser.parse_args()
    if args.exact_assets and args.assets_dir is None:
        parser.error('--exact-assets requires --assets-dir')
    signed = tool(args.apksigner, 'verify', '--verbose', '--print-certs', str(args.apk))
    certs = sorted(re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]{64})\s*$', signed, re.M))
    if not certs:
        raise ValueError('Could not read signer certificate digest')
    badging = tool(args.aapt, 'dump', 'badging', str(args.apk))
    package_line = next((line for line in badging.splitlines() if line.startswith('package: ')), '')
    fields = dict(re.findall(r"(\w+)='([^']*)'", package_line))
    label_line = re.search(r"^application-label:'(.*)'$", badging, re.M)
    label = label_line.group(1) if label_line else None
    if args.label is not None and label != args.label:
        raise ValueError(f'Unexpected default application label: {label!r}')
    with args.apk.open('rb') as stream:
        sha = digest(stream)
    package = fields.get('name')
    if not package or (args.package and args.package != package):
        raise ValueError(f'Unexpected package: {package!r}')
    if args.sha256 and args.sha256.lower() != sha:
        raise ValueError(f'APK digest mismatch: {sha}')
    if args.cert_sha256 and [args.cert_sha256.replace(':', '').lower()] != [s.lower() for s in certs]:
        raise ValueError(f'Unexpected signer(s): {certs}')
    result = {'package': package, 'label': label, 'version_code': fields['versionCode'],
              'version_name': fields['versionName'], 'bytes': args.apk.stat().st_size,
              'sha256': sha, 'signer_sha256': certs}
    if args.assets_dir is not None:
        result['assets'] = check_assets(args.apk, args.assets_dir, args.exact_assets)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, BadZipFile) as error:
        sys.exit(f'APK verification failed: {error}')
