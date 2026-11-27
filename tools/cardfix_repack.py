#!/usr/bin/env python3
"""Swap files inside an OrangeFox AIO release payload (no AOSP build needed).

Takes an AIO installer zip, replaces files that live inside lgz_cluster.lgz
(e.g. system/bin/recovery-pixel-boot, system/bin/otg_test.sh), updates their
lines in ramdisk-files.sha256sum, and writes a new installer zip whose
payload differs from the original ONLY in those files.

Requires: python3 with the `lz4` module (pip install lz4) and the host LGZ
tool from this tree: include/prebuilt/lgz_compress_full_x64.

Usage:
  cardfix_repack.py <release.zip> <out.zip> <lgz_tool> <tag> \
      system/bin/recovery-pixel-boot=./recovery-pixel-boot \
      system/bin/otg_test.sh=./otg_test.sh

<tag> is appended to the payload name (…-aio.ramdisk.lz4 -> …_<tag>-aio…).
"""
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

import lz4.block

LZ4_LEGACY = 0x184C2102
BLOCK = 8 << 20


def lz4_legacy_decode(data):
    assert struct.unpack('<I', data[:4])[0] == LZ4_LEGACY, 'not a legacy lz4 payload'
    i, out = 4, []
    while i < len(data):
        n = struct.unpack('<I', data[i:i + 4])[0]
        i += 4
        if n == LZ4_LEGACY:
            continue
        out.append(lz4.block.decompress(data[i:i + n], uncompressed_size=BLOCK))
        i += n
    return b''.join(out)


def lz4_legacy_encode(raw):
    out = bytearray(struct.pack('<I', LZ4_LEGACY))
    for i in range(0, len(raw), BLOCK):
        c = lz4.block.compress(raw[i:i + BLOCK], mode='high_compression',
                               compression=12, store_size=False)
        out += struct.pack('<I', len(c)) + c
    return bytes(out)


def cpio_entries(raw):
    """Yield (name, header_fields, data, end_offset) for a newc archive."""
    p = 0
    while True:
        h = raw[p:p + 110]
        assert h[:6] in (b'070701', b'070702'), 'not a newc cpio'
        f = [int(h[6 + 8 * k:14 + 8 * k], 16) for k in range(13)]
        name = raw[p + 110:p + 110 + f[11] - 1].decode()
        q = (p + 110 + f[11] + 3) & ~3
        data = raw[q:q + f[6]]
        p = (q + f[6] + 3) & ~3
        yield name, h[:6], f, data, p
        if name == 'TRAILER!!!':
            return


def cpio_rebuild(raw, replace):
    out, seen, end = bytearray(), set(), 0
    pad = lambda b: b + b'\0' * ((4 - len(b) % 4) % 4)
    for name, magic, f, data, end in cpio_entries(raw):
        if name in replace:
            data = replace[name]
            f[6] = len(data)
            seen.add(name)
        hdr = magic + b''.join(b'%08X' % v for v in f)
        out += pad(hdr + name.encode() + b'\0') + pad(data)
    assert seen == set(replace), ('missing in cpio', set(replace) - seen)
    return bytes(out) + raw[end:]  # keep the original trailing padding


def lgz_manifest(listing):
    """`lgz list` output -> pack manifest with the same order and metadata."""
    lines = []
    for line in listing.splitlines():
        m = re.match(r'^([FZ]) (\S{9}) (\S+)\s+(\S+)\s+\d+ (.+?)(?: \(zip, \d+ entries\))?$', line)
        if not m:
            continue
        kind, perm, owner, ctx, path = m.groups()
        mode = sum(1 << (8 - i) for i, c in enumerate(perm) if c != '-')
        lines.append(f"{'file' if kind == 'F' else 'zip'} {path} {mode:o} {owner} {ctx}")
    return '\n'.join(lines) + '\n'


def main():
    if len(sys.argv) < 6:
        sys.exit(__doc__)
    src_zip, out_zip, lgz, tag = sys.argv[1:5]
    swaps = dict(a.split('=', 1) for a in sys.argv[5:])
    work = tempfile.mkdtemp(prefix='cardfix_')
    zin = zipfile.ZipFile(src_zip)
    old_name = next(n for n in zin.namelist() if n.endswith('-aio.ramdisk.lz4'))
    new_name = old_name.replace('-aio.ramdisk.lz4', f'_{tag}-aio.ramdisk.lz4')

    raw = lz4_legacy_decode(zin.read(old_name))
    files = {n: d for n, _, _, d, _ in cpio_entries(raw)}

    # 1. LGZ cluster: unpack, swap, repack with identical order + metadata
    cl_old = os.path.join(work, 'old.lgz')
    open(cl_old, 'wb').write(files['lgz_cluster.lgz'])
    tree = os.path.join(work, 'tree')
    os.makedirs(tree)
    subprocess.run([lgz, 'decompress', cl_old, '.'], cwd=tree, check=True,
                   stdout=subprocess.DEVNULL)
    for rel, src in swaps.items():
        dst = os.path.join(tree, rel)
        assert os.path.isfile(dst), f'{rel} is not inside lgz_cluster.lgz'
        shutil.copyfile(src, dst)
    listing = subprocess.run([lgz, 'list', cl_old], check=True, text=True,
                             capture_output=True).stdout
    man = os.path.join(work, 'manifest.txt')
    open(man, 'w').write(lgz_manifest(listing))
    cl_new = os.path.join(work, 'new.lgz')
    subprocess.run([lgz, 'pack', man, cl_new, '-l', '1', '--preserve-all'],
                   cwd=tree, check=True)

    # 2. ramdisk-files.sha256sum: refresh the swapped files' lines
    sums = files['ramdisk-files.sha256sum'].decode()
    for rel, src in swaps.items():
        h = hashlib.sha256(open(src, 'rb').read()).hexdigest()
        sums, n = re.subn(r'^[0-9a-f]{64}  ' + re.escape('./' + rel) + '$',
                          f'{h}  ./{rel}', sums, flags=re.M)
        assert n == 1, f'{rel} not listed in ramdisk-files.sha256sum'

    payload = lz4_legacy_encode(cpio_rebuild(raw, {
        'lgz_cluster.lgz': open(cl_new, 'rb').read(),
        'ramdisk-files.sha256sum': sums.encode(),
    }))

    # 3. installer zip: same entries, renamed payload, export.txt pointing at it
    with zipfile.ZipFile(out_zip, 'w') as zout:
        for i in zin.infolist():
            data = zin.read(i.filename)
            ni = zipfile.ZipInfo(i.filename, i.date_time)
            ni.external_attr, ni.compress_type, ni.create_system = \
                i.external_attr, i.compress_type, i.create_system
            if i.filename == old_name:
                ni.filename = ni.orig_filename = new_name
                data = payload
            elif i.filename == 'export.txt':
                data = data.decode().replace('RECOVERY_IMG=' + old_name,
                                             'RECOVERY_IMG=' + new_name).encode()
            zout.writestr(ni, data)
    shutil.rmtree(work)
    print(f'{out_zip}: payload {new_name} ({len(payload)} bytes)')


if __name__ == '__main__':
    main()
