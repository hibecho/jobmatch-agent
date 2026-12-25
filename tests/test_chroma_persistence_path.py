import os
from pathlib import Path
import subprocess
import sys


def test_reopens_persisted_index_under_unicode_project_path(tmp_path):
    project = tmp_path / '企业知识库'
    project.mkdir()
    env = dict(os.environ)
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    code = '''
import sys
from app.core.config import Settings
from app.knowledge import KnowledgeBase
kb = KnowledgeBase(Settings(data_dir='storage'))
collection = kb._collection()
if sys.argv[1] == 'write':
    collection.upsert(ids=[str(i) for i in range(1100)],
                      embeddings=[[float(i % 7), 1., 2., 3.] for i in range(1100)])
assert len(collection.get(include=[])['ids']) == 1100
'''
    for mode in ('write', 'read'):
        result = subprocess.run([sys.executable, '-c', code, mode], cwd=project,
                                env=env, capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stderr
