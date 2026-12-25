"""Validate the recruitment corpus and add only its Markdown files to the local KB."""
from pathlib import Path
from datetime import date, datetime, timezone
import hashlib
import importlib.util
import json
import time
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
spec=importlib.util.spec_from_file_location('recruitment_collector',ROOT/'scripts/collect_recruitment.py')
collector=importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)
OUT=collector.OUT


def main():
    from app.core.config import Settings
    from app.knowledge import KnowledgeBase
    rows=json.loads((OUT/'collected.json').read_text(encoding='utf-8'))
    assert len(rows)>=101
    assert len({collector.company_key(r['company']) for r in rows})==len(rows)
    assert len({r['source_url'] for r in rows})==len(rows)
    body_hashes=set()
    for row in rows:
        assert collector.START<=date.fromisoformat(row['published_date'])<=collector.END
        raw=(OUT/row['raw_file']).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==row['raw_sha256']
        actual=collector.parse_zju(raw,row['source_url'])
        for key in ['company','title','published_date','body','work_location']:
            assert actual[key]==row[key],(row['company'],key)
        digest=hashlib.sha256(row['body'].encode()).hexdigest()
        assert digest not in body_hashes, 'Identical body under different employers'
        body_hashes.add(digest)
        document=(OUT/row['document_file']).read_text(encoding='utf-8')
        assert document==collector.render(row)
    settings=Settings()
    kb=KnowledgeBase(settings)
    before=kb.status().model_dump()
    corpus_ids=[]
    for row in rows:
        path=OUT/row['document_file']
        for attempt in range(5):
            try:
                result=kb.import_file(path)
                break
            except PermissionError:
                if attempt==4: raise
                time.sleep(.2*(attempt+1))
        corpus_ids.append(result['document_id'])
    status=kb.build().model_dump()
    states={r['document_id']:r for r in kb.list_documents()}
    assert all(states[i]['indexed'] for i in corpus_ids)
    collection=kb._collection()
    counts={row['company']:len(collection.get(where={'document_id':doc_id},include=[])['ids'])
            for row,doc_id in zip(rows,corpus_ids)}
    assert all(counts.values())
    checks=[]
    # Scope checks establish local retrieval works without spending generation tokens.
    for row,doc_id in list(zip(rows,corpus_ids))[:10]:
        hits=kb.retrieve('招聘对象 学历 专业 应届毕业生',3,[doc_id])
        assert hits and all(h.document_id==doc_id for h in hits)
        checks.append({'company':row['company'],'document_id':doc_id,
                       'hits':len(hits),'sources':[h.source for h in hits]})
    stats=dict(companies=len(rows),documents=len(rows),zhejiang_job_location=sum(r['zhejiang_job_location_match'] for r in rows),
               tech_industry=sum(r['tech_industry_match'] for r in rows),
               tech_role_keywords=sum(r['tech_role_keyword_match'] for r in rows),
               campus_or_graduate=sum(r['campus_or_graduate_match'] for r in rows),
               preferred_brand_matches=sum(bool(r['preference_brand_match']) for r in rows),
               earliest_publication=min(r['published_date'] for r in rows),
               latest_publication=max(r['published_date'] for r in rows),
               expired_deadline=sum(r['vacancy_status']=='公告截止日期已过' for r in rows),
               body_characters=sum(len(r['body']) for r in rows),
               all_source_host='www.career.zju.edu.cn',
               official_university_platform=True,not_all_employer_websites=True)
    report=dict(verified_at_utc=datetime.now(timezone.utc).isoformat(),statistics=stats,
                date_window=[str(collector.START),str(collector.END)],before_index=before,after_index=status,
                document_ids=dict(zip((r['company'] for r in rows),corpus_ids)),
                document_chunk_counts=counts,retrieval_checks=checks,paid_generation_calls=0)
    (OUT/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (OUT/'README.md').write_text(
        '# 企业招聘知识库\n\n'
        '本批次来自浙江大学官方就业服务平台的企业招聘发布页，不冒充企业官网。'
        '按企业全称去重，独立子公司分别计数，分公司和部门不计；未经工商数据库逐家核验。\n\n'
        f"时间范围：{collector.START}至{collector.END}；实际发布日期：{stats['earliest_publication']}至{stats['latest_publication']}。\n\n"
        f"共{len(rows)}家企业、{len(rows)}份招聘正文。浙江岗位{stats['zhejiang_job_location']}份；"
        f"软件信息技术相关行业{stats['tech_industry']}份；含技术岗位关键词{stats['tech_role_keywords']}份；"
        f"正文或标题含校园/应届/毕业生标签{stats['campus_or_graduate']}份。各标签可重叠，不能相加。\n\n"
        '浙江标签按页面工作地点判断，不表示企业总部位于浙江。品牌偏好名单匹配不是权威排名。'
        '招聘条件以正文为准，标签属于规则提取，不是独立事实核验。\n\n'
        '## 文件\n\n- documents/：每企业一份UTF-8 Markdown，已作为检索文档入库。\n'
        '- raw/：完整原始HTML快照，仅用于核对，不执行其中脚本，不入库。\n'
        '- sources.json / sources.csv：企业、日期、地区、URL、原文SHA256和标签清单。\n'
        '- collected.json：提取正文与全部溯源字段。\n'
        '- rejected.json / quality_exclusions.json：采集或审核不合格记录（如存在）。\n'
        '- verification.json：日期、唯一性、原始网页重解析与实际索引验证。\n\n'
        '## 使用\n\n资料已经写入项目本地storage/documents及Chroma，未调用付费生成模型。'
        '运行现有API/UI即可检索；界面最多同时选择10份资料，不选择则检索全部资料。'
        '建议问题包含公司名称、职位或招聘批次；不据这些资料推断未写明的待遇、录用概率。\n\n'
        '这是历史招聘公告快照；近三年不等于当前仍开放。截止日期已过或未核实现时状态均在每份文档标注，'
        '投递前回原始平台和企业招聘官网确认。公开发布不等于开放转载许可，本批次用于本地检索，未公开发布或提交Git。\n',
        encoding='utf-8')
    print(json.dumps({'statistics':stats,'index':status,'retrieval_checks':len(checks)},ensure_ascii=True),flush=True)


if __name__=='__main__': main()
