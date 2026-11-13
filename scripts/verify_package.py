"""Validate skill resources, UTF-8, Python syntax and pinned MIT provenance offline."""
import ast
import hashlib
import json
from pathlib import Path
import re


def verify(root=None):
    root=Path(root or Path(__file__).resolve().parents[1]).resolve()
    problems=[]
    source=json.loads((root/'upstream.json').read_text(encoding='utf-8'))
    for item in source['files']:
        path=root/item['vendored_path']
        if hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:
            problems.append('Upstream hash mismatch: '+item['vendored_path'])
    for path in root.rglob('*'):
        if not path.is_file() or '__pycache__' in path.parts:continue
        if path.suffix in ('.md','.yaml','.py','.json','.txt'):
            try:text=path.read_text(encoding='utf-8')
            except UnicodeError:problems.append('Invalid UTF-8: '+str(path.relative_to(root)));continue
            if '\ufffd' in text:problems.append('Replacement character: '+str(path.relative_to(root)))
            if path.suffix=='.py':ast.parse(text,filename=str(path))
            if path.suffix=='.md':
                for target in re.findall(r'\]\(([^)]+)\)',text):
                    if '://' in target or target.startswith('#'):continue
                    if not (path.parent/target.split('#')[0]).exists():problems.append('Missing linked file: '+target)
    yaml=(root/'agents/openai.yaml').read_text(encoding='utf-8')
    if '$seo-yandex' not in yaml:problems.append('UI prompt does not name the skill.')
    result={'package':str(root),'upstream_commit':source['commit'],'upstream_hashes_verified':len(source['files']),
            'problems':problems,'valid':not problems}
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if not problems else 1


if __name__=='__main__':raise SystemExit(verify())
