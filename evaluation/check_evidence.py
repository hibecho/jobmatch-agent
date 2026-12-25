# 独立证据检查：使用核验题集观察候选片段到最终证据的筛选行为。
# 使用临时知识库和独立虚构语料，不访问应用资料库，不调用生成模型。
# 结合 KnowledgeBase 检索与 select_contexts 筛选保存检查结果。
# 用于分析证据是否被保留，不能代替模型回答质量的端到端评估。

"""独立虚构语料的候选证据检查；不调用生成模型，不访问应用资料库。"""
import hashlib
import json
import tempfile
from pathlib import Path

from app.core.config import ROOT, Settings
from app.evidence import select_contexts
from app.knowledge import KnowledgeBase


def main():
    dataset_path = ROOT / 'data/retrieval_checks_v1.json'
    data = json.loads(dataset_path.read_text(encoding='utf-8'))
    rows = []
    with tempfile.TemporaryDirectory(prefix='kb-evidence-check-', ignore_cleanup_errors=True) as temporary:
        settings = Settings(_env_file=None, data_dir=Path(temporary),
                            embedding_revision='7999e1d3359715c523056ef9478215996d62a620',
                            embedding_local_files_only=True, chunk_size=200, overlap=20, deepseek_api_key='')
        kb = KnowledgeBase(settings)
        for doc in data['documents']:
            source = Path(temporary) / doc['source']
            source.write_text(doc['text'], encoding='utf-8')
            kb.import_file(source)
        status = kb.build()
        for case in data['cases']:
            docs = kb.retrieve(case['query'], 3)
            selections = {}
            for enabled, name in ((False, 'strict'), (True, 'guarded')):
                result = select_contexts(docs, case['query'], 6000, 3,
                                        strong_min_similarity=0.5, rescue_enabled=enabled,
                                        rescue_min_similarity=0.4, rescue_min_lexical_coverage=0.75)
                selections[name] = {
                    'summary': result.summary,
                    'contexts': [doc.model_dump() for doc in result.contexts],
                    'diagnostics': result.diagnostics,
                    'expected_source_selected': bool(case['source']) and any(doc.source == case['source'] for doc in result.contexts),
                }
            rows.append({**case, 'docs': [doc.model_dump() for doc in docs], **selections})
    summary = {
        'cases': len(rows),
        'answerable_cases': sum(row['should_have_evidence'] for row in rows),
        'answerable_strict_source_hits': sum(row['should_have_evidence'] and row['strict']['expected_source_selected'] for row in rows),
        'answerable_guarded_source_hits': sum(row['should_have_evidence'] and row['guarded']['expected_source_selected'] for row in rows),
        'new_unanswerable_rescues': sum(not row['should_have_evidence'] and row['guarded']['summary']['route'] == 'lexical_rescue' for row in rows),
        'model_calls': 0,
    }
    output = ROOT / 'evaluation/results/evidence_checks_v1.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        'dataset_version': data['version'], 'dataset_sha256': hashlib.sha256(dataset_path.read_bytes()).hexdigest(),
        'index': status.model_dump(), 'config': {'strong_min_similarity': 0.5, 'rescue_min_similarity': 0.4,
                                               'rescue_min_lexical_coverage': 0.75},
        'note': '只检查候选证据和来源，不能代替回答正确性或忠实度评估；小样本不构成通用阈值校准。',
        'summary': summary, 'cases': rows,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
