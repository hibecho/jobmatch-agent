# 单变量评估入口：固定题集和语料，对比两种切分长度的检索与回答表现。
# 默认读取 data/eval_v2.json 与 data/samples 中的 TXT，校验标注并记录哈希。
# 默认基线 100 字符、对照 200 字符；双方 overlap=20、top_k=3。
# 分别使用临时索引，逐题直接调用 RAGService，不经网页，不改应用索引。
# 读取日志中的 docs 和 contexts，调用 metrics 计算逐题指标并汇总。
# 默认不调用生成模型；显式指定 --llm 才读取密钥并允许调用 DeepSeek。
# 输出两组 JSON 与 comparison.json、comparison.md，记录配置、代码和依赖版本。
# 关键词覆盖不是准确率；单轮耗时受首次加载影响，不能直接作为严格性能结论。

"""跑单独的每组实验实际做什么"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import ROOT, Settings
from app.core.errors import AppError
from app.knowledge import KnowledgeBase
from app.rag import RAGService, SYSTEM_PROMPT
from app.schemas import AskRequest
from evaluation.metrics import keyword_coverage, retrieval_metrics, summarize, validate_dataset


def digest(value):
    return hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def read_inputs(dataset_path, corpus_dir):
    dataset_bytes = dataset_path.read_bytes()
    dataset = json.loads(dataset_bytes.decode('utf-8-sig'))
    files = sorted(corpus_dir.glob('*.txt'), key=lambda item: item.name)
    if not files:
        raise ValueError('样例语料目录没有 TXT 文件')
    file_bytes = {path.name: path.read_bytes() for path in files}
    corpus = {name: content.decode('utf-8-sig') for name, content in file_bytes.items()}
    validate_dataset(dataset, corpus)
    corpus_files = {name: digest(content) for name, content in file_bytes.items()}
    return dataset, file_bytes, corpus, {
        'dataset_sha256': digest(dataset_bytes),
        'corpus_sha256': digest(json_bytes(corpus_files)),
        'corpus_file_sha256': corpus_files,
    }


def source_hash():
    files = sorted([*ROOT.joinpath('app').rglob('*.py'), *ROOT.joinpath('evaluation').rglob('*.py')])
    return digest(json_bytes({str(path.relative_to(ROOT)).replace('\\', '/'): digest(path.read_bytes()) for path in files}))


def dependencies():
    result = {}
    for package in ('chromadb', 'scikit-learn', 'sentence-transformers', 'httpx', 'pydantic'):
        try:
            result[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result[package] = None
    return result


def fixed_settings(args):
    # Default experiments must not inherit an API key from .env or process environment.
    env_settings = Settings() if args.llm else None
    if args.llm and (not env_settings.deepseek_api_key or not env_settings.deepseek_model):
        raise ValueError('--llm 需要 .env 中的 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL，不能用 fallback 代替真实模型实验')
    return {
        'embedding_model_name': args.embedding_model,
        'embedding_revision': args.embedding_revision,
        'embedding_local_files_only': args.local_files_only,
        'overlap': args.overlap,
        'top_k': args.top_k,
        'context_budget': args.context_budget,
        'semantic_min_similarity': args.semantic_min_similarity,
        'deepseek_api_key': env_settings.deepseek_api_key if args.llm else '',
        'deepseek_model': env_settings.deepseek_model if args.llm else '',
        'deepseek_base_url': env_settings.deepseek_base_url if args.llm else 'https://api.deepseek.com',
        'llm_timeout': env_settings.llm_timeout if args.llm else 60,
        'llm_max_tokens': env_settings.llm_max_tokens if args.llm else 1500,
    }


def read_record(path, request_id):
    if not path.exists():
        raise RuntimeError('问答未产生可核验日志，评估终止')
    record = json.loads(path.read_text(encoding='utf-8').splitlines()[-1])
    if record.get('request_id') != request_id:
        raise RuntimeError('日志请求 ID 不匹配，评估终止')
    if 'docs' not in record or 'contexts' not in record:
        raise RuntimeError('日志缺少 docs/contexts，评估终止')
    return record


# 1. 创建独立的 KnowledgeBase。
# 2. 将样例文件离线导入实验目录。
# 3. 调用 knowledge.build('rebuild') 建立索引。
# 4. 创建 RAGService。
# 5. 遍历题集，逐题调用 service.answer()。
# 6. 根据请求 ID 读取日志，获得 docs 和 contexts。
# 7. 计算逐题指标，并保存回答、耗时、Token 和错误信息。

def run_experiment(name, chunk_size, directory, options, dataset, file_bytes, corpus, provenance):
    settings = Settings(_env_file=None, data_dir=directory, chunk_size=chunk_size, **options)
    knowledge = KnowledgeBase(settings)
    started = time.perf_counter()
    for filename, content in file_bytes.items():
        source_dir = Path(directory) / "source_files"
        source_dir.mkdir(exist_ok=True)
        source = source_dir / filename
        source.write_bytes(content)
        knowledge.import_file(source)
    status = knowledge.build('rebuild')
    build_ms = round((time.perf_counter() - started) * 1000, 3)
    service = RAGService(settings, knowledge)
    rows = []
    for question in dataset['questions']:
        request_id = f'{name}-{question["id"]}-{uuid.uuid4().hex}'
        error = None
        try:
            response = service.answer(AskRequest(question=question['query'], top_k=settings.top_k), request_id)
            body = response.model_dump()
        except AppError as exc:
            # Keep service errors as errors; never count them as a successful refusal.
            error = {'code': exc.code, 'status_code': exc.status_code, 'message': exc.message}
            body = {'answer': None, 'path': 'error', 'token_usage': None, 'request_id': request_id}
        record = read_record(directory / 'logs' / 'requests.jsonl', request_id)
        docs, contexts = record['docs'], record['contexts']
        row = {
            **question,
            'request_id': request_id,
            'answer': body['answer'],
            'docs': docs,
            'contexts': contexts,
            'sources': body.get('sources', contexts),
            'path': body['path'],
            'latency_ms': body.get('latency_ms', record['latency_ms']),
            'token_usage': body['token_usage'],
            'token_usage_unavailable_reason': record.get('token_usage_unavailable_reason') or ('调用失败，未提供用量' if error else None),
            'error': error,
            'retrieval': None if question['should_refuse'] else retrieval_metrics(docs, question['expected_doc_snippets'], corpus),
            'answer_keyword_coverage_proxy': keyword_coverage(body['answer'], question['answer_keywords']),
        }
        rows.append(row)
    # Secrets and transient absolute paths must not be serialized.
    public_options = {key: value for key, value in options.items() if key != 'deepseek_api_key'}
    return {
        'experiment_id': name,
        'config': {
            **public_options,
            **status.model_dump(),
            **provenance,
            'dataset_version': dataset['dataset_version'],
            'source_corpus_version': dataset['source_corpus_version'],
            'chunk_size_unit': 'chars',
            'prompt_version': 'evidence-v1',
            'prompt_sha256': digest(SYSTEM_PROMPT.encode('utf-8')),
            'llm_temperature': 0,
            'llm_thinking': 'disabled',
            'answer_mode': 'deepseek' if options['deepseek_api_key'] else 'extractive_fallback',
            'llm_model': options['deepseek_model'] if options['deepseek_api_key'] else None,
            'judge_model': None,
            'judge_tokens_included': False,
        },
        'cost': {'build_ms': build_ms, 'index_chunk_count': status.chunk_count},
        'summary': summarize(rows),
        'questions': rows,
    }


def failure_cases(experiments):
    cases = []
    for experiment in experiments:
        for row in experiment['questions']:
            reasons = []
            if row['path'] == 'error':
                reasons.append('系统错误，不能算作成功回答或拒答')
            if row['should_refuse'] and row['path'] != 'refusal':
                reasons.append('无答案题未明确拒答')
            if not row['should_refuse']:
                if row['retrieval']['recall_at_k'] < 1:
                    reasons.append('检索未完整覆盖全部标注证据')
                if row['path'] == 'refusal':
                    reasons.append('有答案题误拒答')
                if row['answer_keyword_coverage_proxy'] < 1:
                    reasons.append('关键事实字符串代理未全覆盖，需人工核查同义表达或缺失事实')
            if reasons:
                cases.append({
                    'experiment_id': experiment['experiment_id'], 'question_id': row['id'],
                    'query': row['query'], 'observed_reasons': reasons,
                    'path': row['path'], 'retrieval': row['retrieval'],
                    'answer_keyword_coverage_proxy': row['answer_keyword_coverage_proxy'],
                    'answer': row['answer'],
                    'next_check': '对照该题 expected_doc_snippets、docs、contexts 与回答人工检查；不据代理分数直接判定忠实度。',
                })
    return cases


def write_comparison(experiments, output, manifest):
    first, second = experiments
    cases = failure_cases(experiments)
    distinct = []
    for case in cases:
        if case['question_id'] not in {item['question_id'] for item in distinct}:
            distinct.append(case)
    selected = distinct[:3]
    result = {
        **manifest,
        'controlled_variable': 'chunk_size',
        'fairness': '两组固定语料、数据集、Embedding、Prompt、Top-K、overlap、阈值和上下文预算；仅 chunk_size 改变。模型/索引首次加载预热不同，延迟不作为严格性能结论。',
        'experiments': [{'experiment_id': item['experiment_id'], 'config': item['config'], 'cost': item['cost'], 'summary': item['summary']} for item in experiments],
        'failure_cases': cases,
        'selected_failure_cases': selected,
        'failure_case_requirement': {
            'actual_distinct_failed_questions': len(distinct),
            'at_least_three_observed': len(distinct) >= 3,
            'note': '只列实际观察，不虚构失败。' if len(distinct) >= 3 else '实际失败不足三个；后续扩充独立挑战集并重新运行，不得补造案例。',
        },
        'manual_review_checklist': ['逐题核对回答是否被 contexts 支持', '核查跨段事实是否完整', '检查无答案题相关词干扰下的拒答行为'],
    }
    (output / 'comparison.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = [
        '# 单变量评估结果', '',
        f"运行模式：{first['config']['answer_mode']}。主变量：chunk_size（{first['config']['chunk_size']} → {second['config']['chunk_size']} 字符）。",
        '', '关键词覆盖仅为代理，不能据此宣称答案正确性或忠实度通过。未使用 LLM 裁判。', '',
        '| 指标 | baseline | optimized |', '| --- | ---: | ---: |',
    ]
    for key in ('hit_at_k', 'mrr', 'recall_at_k', 'precision_at_k'):
        lines.append(f"| {key} | {first['summary']['retrieval'][key]:.4f} | {second['summary']['retrieval'][key]:.4f} |")
    for key in ('answer_keyword_coverage_proxy', 'correct_refusal_rate', 'false_refusal_rate', 'error_rate', 'mean_latency_ms'):
        lines.append(f"| {key} | {first['summary'][key]:.4f} | {second['summary'][key]:.4f} |")
    lines += ['', '优化代价：', '', f"- Chunk 数：{first['cost']['index_chunk_count']} → {second['cost']['index_chunk_count']}。",
              f"- 建索引毫秒：{first['cost']['build_ms']} → {second['cost']['build_ms']}（包含本轮建库开销，首次加载不等价）。",
              f"- 上游已报告 Token 合计：{first['summary']['token_usage_reported_sum']} → {second['summary']['token_usage_reported_sum']}；null 表示未调用或未报告。",
              '', '实际观察的失败案例：', '']
    for case in selected:
        lines.append(f"- {case['experiment_id']} / {case['question_id']}：{'；'.join(case['observed_reasons'])}。问题：{case['query']}")
    if len(selected) < 3:
        lines.append('- 实际失败不足三个，不虚构；详见 comparison.json 的待人工核查清单。')
    lines += ['', result['fairness'], '', '逐题答案、检索 docs、实际 contexts、路径、延迟和 Token 见两份实验 JSON。', '']
    (output / 'comparison.md').write_text('\n'.join(lines), encoding='utf-8')
    return result


def parser():
    command = argparse.ArgumentParser(description='隔离索引的单变量 RAG 评估；默认不调用付费模型')
    command.add_argument('--dataset', type=Path, default=ROOT / 'data' / 'eval_v2.json')
    command.add_argument('--corpus', type=Path, default=ROOT / 'data' / 'samples')
    command.add_argument('--output', type=Path, default=ROOT / 'evaluation' / 'results')
    command.add_argument('--embedding-model', default='BAAI/bge-small-zh-v1.5')
    command.add_argument('--embedding-revision', default='')
    command.add_argument('--local-files-only', action='store_true')
    command.add_argument('--llm', action='store_true', help='读取 .env 并真实调用 DeepSeek，可能产生费用')
    command.add_argument('--baseline-chunk-size', type=int, default=100)
    command.add_argument('--optimized-chunk-size', type=int, default=200)
    command.add_argument('--overlap', type=int, default=20)
    command.add_argument('--top-k', type=int, default=3)
    command.add_argument('--context-budget', type=int, default=6000)
    command.add_argument('--semantic-min-similarity', type=float, default=0.5)
    return command


def main(argv=None):
    args = parser().parse_args(argv)
    if args.baseline_chunk_size == args.optimized_chunk_size:
        raise ValueError('baseline 和 optimized 的 chunk_size 必须不同')
    dataset, file_bytes, corpus, provenance = read_inputs(args.dataset, args.corpus)
    options = fixed_settings(args)
    # Validate both configurations before building either index or making paid calls.
    for size in (args.baseline_chunk_size, args.optimized_chunk_size):
        Settings(_env_file=None, data_dir=Path(tempfile.gettempdir()) / 'rag-eval-validation-only', chunk_size=size, **options)
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        'created_at_utc': datetime.now(timezone.utc).isoformat(),
        'python_version': platform.python_version(),
        'dependency_versions': dependencies(),
        'code_sha256': source_hash(),
        **provenance,
    }
    experiments = []
    with tempfile.TemporaryDirectory(prefix='rag-evaluation-', ignore_cleanup_errors=True) as temporary:
        for name, size in (('baseline_v1', args.baseline_chunk_size), ('optimized_v1', args.optimized_chunk_size)):
            result = run_experiment(name, size, Path(temporary) / name, options, dataset, file_bytes, corpus, provenance)
            result.update(manifest)
            experiments.append(result)
            (args.output / f'{name}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    comparison = write_comparison(experiments, args.output, manifest)
    print(json.dumps({
        'output': str(args.output.resolve()),
        'mode': experiments[0]['config']['answer_mode'],
        'retrieval': {item['experiment_id']: item['summary']['retrieval'] for item in experiments},
        'actual_distinct_failed_questions': comparison['failure_case_requirement']['actual_distinct_failed_questions'],
    }, ensure_ascii=False, indent=2))
    return comparison


if __name__ == '__main__':
    main()
