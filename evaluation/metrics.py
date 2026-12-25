# 指标实现：校验题集，根据标准证据与实际候选计算可复核分数。
# 忽略空白后定位原文位置，避免指标依赖随切分变化的 chunk_id。
# Hit/MRR 看命中和首个相关排名；Precision 为相关片段数除以实际返回数。
# Recall 统计完整覆盖的证据单元；多个片段可共同覆盖，重复位置只计一次。
# 调用方传入 docs 计算检索指标，无答案题不参与有答案检索统计。
# 关键词覆盖只检查字符串，不做标准答案语义评分，不能证明忠实度。
# 汇总拒答、误拒答、错误率、耗时及上游实际报告的 Token 用量。

"""检索指标计算"""

import re


def normalize(text):
    """Ignore whitespace only; preserve punctuation and letter case."""
    return re.sub(r'\s+', '', text)


def unique_span(text, part, label):
    start = text.find(part)
    if not part or start < 0:
        raise ValueError(f'{label} 未在原文中找到')
    if text.find(part, start + 1) >= 0:
        raise ValueError(f'{label} 在原文中不唯一，不能可靠定位')
    return start, start + len(part)


def validate_dataset(dataset, corpus):
    if not dataset.get('dataset_version') or not dataset.get('source_corpus_version'):
        raise ValueError('评估集必须提供版本标注')
    questions = dataset.get('questions')
    if not isinstance(questions, list) or not questions:
        raise ValueError('评估集缺少 questions')
    seen = set()
    normalized = {source: normalize(text) for source, text in corpus.items()}
    for row in questions:
        required = ('id', 'category', 'query', 'ground_truth_answer', 'expected_doc_snippets', 'answer_keywords', 'should_refuse')
        if any(key not in row for key in required):
            raise ValueError('题目标注缺失')
        if not isinstance(row['id'], str) or not row['id'] or row['id'] in seen:
            raise ValueError('题目 ID 缺失或重复')
        seen.add(row['id'])
        if row['category'] not in ('fact', 'multi_hop', 'unanswerable'):
            raise ValueError(f"{row['id']} 类别无效")
        if not all(isinstance(row[key], str) and row[key].strip() for key in ('query', 'ground_truth_answer')):
            raise ValueError(f"{row['id']} 缺少问题或标准答案")
        if not isinstance(row['should_refuse'], bool) or row['should_refuse'] != (row['category'] == 'unanswerable'):
            raise ValueError(f"{row['id']} 拒答标注与类别不一致")
        evidence, keywords = row['expected_doc_snippets'], row['answer_keywords']
        if not isinstance(evidence, list) or not isinstance(keywords, list):
            raise ValueError(f"{row['id']} 证据和关键词必须为列表")
        if row['should_refuse']:
            if evidence or keywords:
                raise ValueError(f"{row['id']} 无答案题不得伪造证据或关键词")
            continue
        if not evidence or not keywords or any(not isinstance(word, str) or not word.strip() for word in keywords):
            raise ValueError(f"{row['id']} 有答案题缺少证据或关键事实标注")
        seen_evidence = set()
        for unit in evidence:
            if not isinstance(unit, dict) or unit.get('source') not in corpus or not isinstance(unit.get('snippet'), str):
                raise ValueError(f"{row['id']} 证据来源或片段缺失")
            pair = (unit['source'], normalize(unit['snippet']))
            if pair in seen_evidence:
                raise ValueError(f"{row['id']} 重复证据单元")
            seen_evidence.add(pair)
            unique_span(normalized[unit['source']], pair[1], f"{row['id']} 证据")
        if row['category'] == 'multi_hop' and len(evidence) < 2:
            raise ValueError(f"{row['id']} 跨段题至少需要两个证据单元")
    if {row['category'] for row in questions} != {'fact', 'multi_hop', 'unanswerable'}:
        raise ValueError('评估集必须同时包含 fact、multi_hop、unanswerable 三类题')


def retrieval_metrics(retrieved, evidence, corpus):
    """Hit/MRR: any overlap. Recall: fully covered evidence units. Precision: overlapping items / actual items.

    Chunks may jointly cover an evidence unit. Positions are located in normalized
    source text, and overlapping positions count once. Ambiguous positions abort.
    """
    if not evidence:
        raise ValueError('无答案题不参与有答案检索指标')
    normalized = {source: normalize(text) for source, text in corpus.items()}
    units = [(unit['source'], unique_span(normalized[unit['source']], normalize(unit['snippet']), '证据')) for unit in evidence]
    covered = [set() for _ in units]
    relevance = []
    for doc in retrieved:
        source = doc['source']
        if source not in normalized:
            raise ValueError('检索来源不在冻结语料中')
        start, end = unique_span(normalized[source], normalize(doc['content']), '检索片段')
        relevant = False
        for i, (expected_source, (left, right)) in enumerate(units):
            if source == expected_source and max(start, left) < min(end, right):
                relevant = True
                covered[i].update(range(max(start, left), min(end, right)))
        relevance.append(relevant)
    first = next((i + 1 for i, relevant in enumerate(relevance) if relevant), None)
    recalled = [len(coverage) == right - left for coverage, (_, (left, right)) in zip(covered, units)]
    return {
        'hit_at_k': float(any(relevance)),
        'mrr': 1 / first if first else 0.0,
        'recall_at_k': sum(recalled) / len(units),
        'precision_at_k': sum(relevance) / len(retrieved) if retrieved else 0.0,
        'evidence_units_recalled': sum(recalled),
        'evidence_units_total': len(units),
        'relevant_ranks': [i + 1 for i, value in enumerate(relevance) if value],
    }


def keyword_coverage(answer, keywords):
    if not keywords:
        return None
    text = normalize(answer or '')
    return sum(normalize(keyword) in text for keyword in keywords) / len(keywords)


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def summarize(rows):
    answerable = [row for row in rows if not row['should_refuse']]
    unanswerable = [row for row in rows if row['should_refuse']]
    paths = {path: sum(row['path'] == path for row in rows) for path in ('normal', 'fallback', 'refusal', 'error')}
    usage = [row.get('token_usage') for row in rows]
    # No model call or absent upstream reporting remains null, never invented zero.
    token_totals = {
        name: sum(value[name] for value in usage if value and value.get(name) is not None)
        if any(value and value.get(name) is not None for value in usage) else None
        for name in ('prompt', 'completion', 'total')
    }
    return {
        'question_count': len(rows), 'answerable_count': len(answerable), 'unanswerable_count': len(unanswerable),
        'retrieval': {name: mean(row['retrieval'][name] for row in answerable)
                      for name in ('hit_at_k', 'mrr', 'recall_at_k', 'precision_at_k')},
        'answer_keyword_coverage_proxy': mean(row['answer_keyword_coverage_proxy'] for row in answerable),
        'correct_refusal_rate': mean(row['path'] == 'refusal' for row in unanswerable),
        'false_refusal_rate': mean(row['path'] == 'refusal' for row in answerable),
        'error_rate': mean(row['path'] == 'error' for row in rows),
        'mean_latency_ms': mean(row['latency_ms'] for row in rows),
        'token_usage_reported_sum': token_totals,
        'token_usage_reported_question_count': sum(value is not None for value in usage),
        'paths': paths,
        'path_proportions': {name: count / len(rows) if rows else None for name, count in paths.items()},
        'quality_measurement_note': '关键词覆盖仅为字符串代理，不等于正确性、忠实度或人工评审；fallback 是摘录演示。',
    }
