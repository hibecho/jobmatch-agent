# 证据筛选模块：将候选 docs 转成有数量和正文长度限制的 contexts。
# 相似度等于 1 - distance；先筛选强相关候选，距离不是答案正确率。
# 调用方启用救援且无强相关候选时，结合较低语义阈值与正文词面覆盖筛选。
# 检查问题对象、明确属性及裁剪后的证据，返回逐片段诊断。
# 此模块不调用模型，不是 BM25 或重排模型；相关性不证明事实充分性。

"""Pure, auditable evidence selection; lexical rescue is intentionally conservative.

Lexical overlap establishes relevance, not factual sufficiency. The generator must
still refuse unsupported conclusions. Rescue thresholds require separate calibration.
"""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass


# Remove generic question framing before constructing content-only anchors.
_QUESTION_FRAMING = (
    '这份文档', '这个文档', '这篇文档', '这篇文章', '这个文件', '这份资料',
    '文档中的', '文件中的', '资料中的', '文章中的', '文档中', '文件中',
    '资料中', '文章中', '介绍一下', '说明一下', '帮我', '请问', '告诉我',
    '有哪些', '哪一些', '是什么', '什么是', '为什么', '如何', '怎么',
    '怎样', '是否', '能否', '可以', '需要', '应该', '必须', '一下',
    '哪些', '多少', '什么', '介绍', '总结', '概述', '讲讲', '有关',
    '关于', '相关', '公司', '本文', '这个', '那个', '这些', '那些',
    '它们', '他的', '它的', '其中', '这里', '那里', '的', '吗', '呢',
)
_GENERIC_TOKENS = {
    '你好', '您好', '谢谢', '再见', '文档', '文件', '资料', '文章', '内容',
    '企业', '公司', '系统', '项目', '问题', '情况', '进行', '使用', '支持',
    '功能', '相关', '目前', '现在', '知识', '问答', '什么', '如何', '多少',
    'hello', 'hi', 'thanks', 'please', 'what', 'how', 'why', 'when', 'where',
    'which', 'who', 'the', 'a', 'an', 'is', 'are', 'do', 'does', 'of', 'in',
    'on', 'for', 'to', 'and', 'or', 'this', 'that', 'it', 'its', 'document',
    'file', 'about', 'can', 'you', 'tell', 'me',
    'system', 'company', 'project', 'information', 'content', 'summary',
    'overview', 'explain', 'help',
}
# Explicit requested properties may not be hidden by a long matching object name.
# This is a conservative guard, not a complete linguistic parser.
_PROPERTIES = (
    '地址', '密码', '端口', '奖金', '工资', '薪资', '舱位', '期限', '额度',
    '金额', '价格', '费用', '材料', '流程', '步骤', '架构', '方法', '格式',
    '版本', '参数', '账号', '认证', '配置', '来源', '时间', '天数', '时长',
    '地点', '位置', '负责人', '审批人', '服务器',
)
_ENGLISH_PROPERTIES = {
    'password', 'address', 'port', 'salary', 'price', 'version', 'apikey',
    'api_key', 'url', 'endpoint', 'host',
}
_WORD = re.compile(r'[a-z][a-z0-9_.+-]*|\d+|[\u3400-\u9fff]+')


def _normalize(value):
    return unicodedata.normalize('NFKC', value).lower()


def _query_features(question):
    text = _normalize(question)
    # Remove the polite prefix without damaging words such as “申请”.
    text = re.sub(r'^\s*请', ' ', text)
    required = [term for term in _PROPERTIES if term in text]
    for phrase in sorted(_QUESTION_FRAMING, key=len, reverse=True):
        text = text.replace(phrase, ' ')
    groups = []
    for word in _WORD.findall(text):
        word = word.rstrip('._+-')
        if re.fullmatch(r'[\u3400-\u9fff]+', word):
            tokens = {word[i:i + 2] for i in range(len(word) - 1)}
        else:
            tokens = {word} if len(word) >= 2 else set()
            if word in _ENGLISH_PROPERTIES:
                required.append(word)
        tokens -= _GENERIC_TOKENS
        if tokens:
            groups.append(tokens)
    tokens = set().union(*groups) if groups else set()
    # One explicit English identifier such as RAG is meaningful; a Chinese
    # generic word or a bare property alone is too little to relax the gate.
    specific_identifier = (len(tokens) == 1 and any(
        re.fullmatch(r'[a-z][a-z0-9_.+-]{2,}', token)
        and token not in _ENGLISH_PROPERTIES for token in tokens
    ))
    return {'tokens': tokens, 'groups': groups, 'required_properties': sorted(set(required)),
            'eligible': len(tokens) >= 2 or specific_identifier}


def _lexical_check(content, features, minimum):
    body = _normalize(content)
    # English words require word boundaries; Chinese anchors use exact bigrams.
    english_words = {word.rstrip('._+-') for word in re.findall(r'[a-z][a-z0-9_.+-]*|\d+', body)}

    def present(token):
        return token in english_words if re.fullmatch(r'[a-z][a-z0-9_.+-]*|\d+', token) else token in body

    matched = {token for token in features['tokens'] if present(token)}
    coverage = len(matched) / len(features['tokens']) if features['tokens'] else 0.0
    missing_properties = [term for term in features['required_properties'] if not present(term)]
    # Every non-generic query segment must have at least one matched anchor. A
    # long object segment cannot compensate for an entirely absent second object.
    missing_groups = [sorted(group) for group in features['groups'] if not group & matched]
    passed = features['eligible'] and coverage >= minimum and not missing_properties and not missing_groups
    return {
        'coverage': round(coverage, 6),
        'matched_tokens': sorted(matched),
        'missing_tokens': sorted(features['tokens'] - matched),
        'missing_properties': missing_properties,
        'missing_query_groups': missing_groups,
        'passed': passed,
    }


@dataclass
class EvidenceSelection:
    contexts: list
    diagnostics: list[dict]
    summary: dict


def select_contexts(docs, question, budget, max_sources, *, strong_min_similarity,
                    rescue_enabled=False, rescue_min_similarity=0.4,
                    rescue_min_lexical_coverage=0.75):
    """Select bounded contexts without IO, mutation or using filenames as evidence.

    Strong semantic candidates preserve previous behavior, including synonym-only
    matches. Rescue is considered only when no nonempty strong candidate exists.
    The caller controls whether semantic-backend/real-model rescue is authorized.
    """
    if budget < 0 or max_sources < 1:
        raise ValueError('证据预算不能为负，来源数量必须大于零')
    if any(not 0 <= value <= 1 for value in (strong_min_similarity, rescue_min_similarity, rescue_min_lexical_coverage)):
        raise ValueError('证据选择阈值必须介于 0 和 1')
    features = _query_features(question)
    scores = [1 - doc.distance for doc in docs]
    strong_exists = any(score >= strong_min_similarity and doc.content.strip() for doc, score in zip(docs, scores))
    route = 'strong' if strong_exists else 'lexical_rescue' if rescue_enabled and features['eligible'] else 'none'
    contexts, diagnostics = [], []
    remaining = budget
    for doc, score in zip(docs, scores):
        lexical = _lexical_check(doc.content, features, rescue_min_lexical_coverage)
        decision = {
            'chunk_id': doc.chunk_id,
            'similarity': score,
            'lexical_coverage': lexical['coverage'],
            'matched_tokens': lexical['matched_tokens'],
            'missing_tokens': lexical['missing_tokens'],
            'missing_properties': lexical['missing_properties'],
            'missing_query_groups': lexical['missing_query_groups'],
            'selected': False,
            'selected_chars': 0,
        }
        if not doc.content.strip():
            reason = 'empty_content'
        elif strong_exists:
            reason = 'strong' if score >= strong_min_similarity else 'below_strong_threshold'
        elif not rescue_enabled:
            reason = 'rescue_disabled'
        elif not features['eligible']:
            reason = 'query_has_insufficient_content_anchors'
        elif score < rescue_min_similarity:
            reason = 'below_rescue_similarity'
        elif lexical['missing_properties']:
            reason = 'requested_property_missing'
        elif lexical['missing_query_groups']:
            reason = 'query_object_missing'
        elif not lexical['passed']:
            reason = 'insufficient_body_lexical_coverage'
        else:
            reason = 'semantic_and_body_lexical_rescue'
        if reason in ('strong', 'semantic_and_body_lexical_rescue'):
            if len(contexts) >= max_sources:
                reason = 'source_limit'
            elif remaining <= 0:
                reason = 'context_budget_exhausted'
            else:
                content = doc.content[:remaining]
                # A rescued chunk must retain its anchors in the actual sent text.
                sent_check = _lexical_check(content, features, rescue_min_lexical_coverage)
                decision['sent_lexical_coverage'] = sent_check['coverage']
                if not content.strip():
                    reason = 'empty_content_after_budget'
                elif reason == 'semantic_and_body_lexical_rescue' and not sent_check['passed']:
                    reason = 'rescue_evidence_lost_to_budget'
                else:
                    contexts.append(doc.model_copy(update={'content': content}))
                    remaining -= len(content)
                    decision.update(selected=True, selected_chars=len(content))
        decision['reason'] = reason
        diagnostics.append(decision)
    filters = Counter(item['reason'] for item in diagnostics if not item['selected'])
    return EvidenceSelection(contexts=contexts, diagnostics=diagnostics, summary={
        'version': 'semantic-body-lexical-v1',
        'route': route if contexts else 'none',
        'strong_candidate_exists': strong_exists,
        'rescue_enabled': rescue_enabled,
        'strong_min_similarity': strong_min_similarity,
        'rescue_min_similarity': rescue_min_similarity,
        'rescue_min_lexical_coverage': rescue_min_lexical_coverage,
        'query_anchors': sorted(features['tokens']),
        'query_required_properties': features['required_properties'],
        'selected_count': len(contexts),
        'selected_chars': budget - remaining,
        'filter_reasons': dict(filters),
        'note': '词面覆盖仅用于相关性救援，不证明事实充分性；救援阈值需独立校准。',
    })
