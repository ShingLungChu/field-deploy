"""Package only explicit deliverables; never customer inputs, test data or credentials."""
import hashlib
import argparse
import json
import shutil
import tarfile
import tomllib
import zipfile
from pathlib import Path
from repository import ROOT, source_files

VERSION=tomllib.loads((ROOT/'pyproject.toml').read_text('utf-8'))['project']['version']
parser=argparse.ArgumentParser()
parser.add_argument('--windows-dir',type=Path,default=ROOT/'dist'/'field-deploy')
args=parser.parse_args()
OUT=ROOT/'releases'
OUT.mkdir(exist_ok=True)
GUIDES=('README.md', 'dev_build.md', 'LICENSE', 'SECURITY.md', 'CONTRIBUTING.md', 'AGENTS.md')
source=source_files()
windows=args.windows_dir.resolve()
if not (windows/'field-deploy.exe').is_file():
    raise SystemExit('Build the Windows executable before packaging')
for folder in ('linux-cp311', 'macos-arm64-cp311', 'macos-x64-cp311'):
    if not any((ROOT/'.work/release-wheels'/folder).glob('*.whl')):
        raise SystemExit('Missing offline dependencies: '+folder)
with zipfile.ZipFile(OUT/f'field-deploy-{VERSION}-source.zip','w',zipfile.ZIP_DEFLATED) as archive:
    for path in source:
        archive.write(path,Path('field-deploy')/path.relative_to(ROOT))

materials = [p for p in source if p.relative_to(ROOT).parts[0] in {'docs','examples'}]
for path in materials:
    dest=windows/path.relative_to(ROOT)
    dest.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(path,dest)
shutil.copyfile(ROOT/'requirements.lock',windows/'requirements.lock')
for guide in GUIDES:
    shutil.copyfile(ROOT/guide,windows/guide)
with zipfile.ZipFile(OUT/f'field-deploy-{VERSION}-windows-x64.zip','w',zipfile.ZIP_DEFLATED) as archive:
    for path in materials:
        archive.write(path,Path('field-deploy')/path.relative_to(ROOT))
    for path in windows.rglob('*'):
        relative=path.relative_to(windows)
        if path.is_file() and (relative.parts[0]=='_internal' or str(relative) in {'field-deploy.exe','start-workbench.cmd',*GUIDES,'requirements.lock'}):
            archive.write(path,Path('field-deploy')/path.relative_to(windows))

linux_wheels=ROOT/'.work/release-wheels/linux-cp311'
with tarfile.open(OUT/f'field-deploy-{VERSION}-linux-x64-py311.tar.gz','w:gz') as archive:
    for path in source:
        archive.add(path,arcname=str(Path('field-deploy')/path.relative_to(ROOT)),recursive=False)
    for path in linux_wheels.glob('*.whl'):
        archive.add(path,arcname='field-deploy/wheelhouse/'+path.name,recursive=False)

for arch, folder, platform in [('arm64','macos-arm64-cp311','darwin-arm64'),('x64','macos-x64-cp311','darwin-x86_64')]:
    wheels=list((ROOT/'.work/release-wheels'/folder).glob('*.whl'))
    if not wheels:
        raise SystemExit('Missing macOS wheels: '+folder)
    with tarfile.open(OUT/f'field-deploy-{VERSION}-macos-{arch}-py311.tar.gz','w:gz') as archive:
        for path in source:
            archive.add(path,arcname=str(Path('field-deploy')/path.relative_to(ROOT)),recursive=False)
        for path in wheels:
            archive.add(path,arcname='field-deploy/wheelhouse/'+platform+'/'+path.name,recursive=False)

records=[]
for path in sorted(OUT.iterdir()):
    if path.suffix not in {'.zip','.gz'} or not path.name.startswith(f'field-deploy-{VERSION}-'):
        continue
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    records.append({'filename':path.name,'bytes':path.stat().st_size,'sha256':sha})
(OUT/'SHA256SUMS.txt').write_text(''.join(f"{r['sha256']}  {r['filename']}\n" for r in records),encoding='ascii')
(OUT/'release-manifest.json').write_text(json.dumps({'version':VERSION,'artifacts':records},indent=2),encoding='utf-8')
shutil.copyfile(OUT/'SHA256SUMS.txt', OUT/f'SHA256SUMS-{VERSION}.txt')
shutil.copyfile(OUT/'release-manifest.json', OUT/f'release-manifest-{VERSION}.json')
print(json.dumps(records,indent=2))
