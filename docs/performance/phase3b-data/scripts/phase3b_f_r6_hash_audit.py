# -*- coding: utf-8 -*-
"""R6 legacy hash audit evidence for Agent D (small committed evidence; no big raw logs)."""
import json, sys, datetime, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase3b_f_core as CORE
OLD_MANIFEST_CONTENT = 'a385fb1b9abebcf8f729301e746683a46d041edd5b2c321a10c042ee5b0ee3ac'
OLD_TREE = '414f5592fc2ebd5743fef9fbdd17e0c3872a378def9f58655bef808fa3f80681'
manifest = Path(os.environ.get('QIO_OLD_DIST_MANIFEST', r'D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-T.manifest.json'))
dist = Path(os.environ.get('QIO_OLD_DIST_T', r'D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-T'))
def main():
    out = {'kind': 'r6-legacy-hash-audit', 'generatedAt': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
           'manifestFile': str(manifest), 'manifestFileSha256': CORE.sha256_file(manifest) if manifest.exists() else None,
           'distRoot': str(dist), 'distExists': dist.is_dir(), 'oldReported': {'manifestContentDigest': OLD_MANIFEST_CONTENT, 'distTreeSha256': OLD_TREE}, 'audit': {}}
    if manifest.exists():
        m = json.loads(manifest.read_text(encoding='utf-8'))
        out['manifestDeclared'] = {k: m.get(k) for k in ('count','bytes','sha256','root')}
        if dist.is_dir():
            tm = CORE.tree_manifest(dist)
            files_match = {f['path']: f['sha256'] for f in m.get('files', [])} == tm['files']
            out['manifestDeclared']['filesMatchOnDiskTree'] = bool(files_match)
            out['audit']['oldManifestContent'] = CORE.audit_legacy_hashes(OLD_MANIFEST_CONTENT, manifest_file=manifest, dist_root=dist)
            out['audit']['oldTree'] = CORE.audit_legacy_hashes(OLD_TREE, manifest_file=manifest, dist_root=dist)
            out['recomputed'] = {'manifestContentDigest': CORE.legacy_manifest_formula(m.get('files', [])), 'manifestFileSha256': CORE.sha256_file(manifest), 'distTreeSha256': tm['sha256'], 'legacyUnsortedManifestMatchesOld': CORE.legacy_manifest_formula(m.get('files', [])) == OLD_MANIFEST_CONTENT, 'treeMatchesOld': tm['sha256'] == OLD_TREE}
    out['conclusion'] = {'algorithmDistinction': ['manifestContentDigest = sha256 over manifest files rows in manifest order (hex + two spaces + path, newline) -- old artifact_manifest.py; content digest, not file digest', 'distTreeSha256 = sha256 over sorted paths path + NUL + filehex + newline -- current phase3b_f_core.tree_manifest unified formula', 'manifestFileSha256 = sha256 of manifest file bytes on disk'], 'candidateWarning': 'Old dist-T manifest/tree audit corresponds to an older candidate build; it must NOT be recorded as new final T. Final T identity must be computed by build_identity after Lead freezes the actual final source commit, dist, exe, sidecar, harness, dataset.', 'buildIdentityFields': list(CORE.IDENTITY_FIELDS)}
    return out
if __name__ == '__main__':
    a = main(); s = json.dumps(a, ensure_ascii=False, indent=2)
    if len(sys.argv) > 1: Path(sys.argv[1]).write_text(s, encoding='utf-8')
    print(s[:4000])