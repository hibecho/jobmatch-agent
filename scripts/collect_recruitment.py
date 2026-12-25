"""Collect public university-hosted employer recruitment notices with provenance."""
from __future__ import annotations
import csv
import hashlib
import json
import re
import time
import urllib.request
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from lxml import html

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data/doc'
START, END = date(2023,11,10), date(2026,11,10)
BRANDS = ['阿里','蚂蚁','网易','华为','腾讯','字节','海康','大华','恒生','同花顺','宇树','群核','新华三','吉利','百度','美团','京东','拼多多','快手','小米','商汤','科大讯飞','深信服','中兴','联想','浪潮','用友','金蝶','招银网络','中控','浙大网新','安恒','每日互动','连连','有赞','涂鸦','菜鸟','淘宝','天猫','钉钉']

def clean(s):
    return re.sub(r'[ \t\xa0]+',' ',s).strip()

def company_key(name):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',name))

def quality_notes(company,title,body):
    notes=[]
    if company=='华数传媒网络有限公司' and '华数传媒控股股份有限公司' in body:
        notes.append('平台发布主体为华数传媒网络有限公司，正文招聘组织方为华数传媒控股股份有限公司；属于集团招聘语境，不据此认定具体签约法人。')
    if company=='农夫山泉股份有限公司' and '2026' in title and '2027' in body[:200]:
        notes.append('页面标题与正文开头的招聘批次年度不一致，原样保留，不自动统一；投递前向招聘单位确认。')
    if company=='鲲动利（杭州）智能科技有限公司' and '蚂蚁' in body:
        notes.append('正文提及蚂蚁相关项目，不代表蚂蚁直接招聘或与蚂蚁签约。')
    if company=='杭州遂玖资产管理有限公司' and '杭州遂玖私募基金管理有限公司' in body:
        notes.append('平台企业名称与正文企业名称不同，均原样保留，未独立核验是否为更名或关联主体；签约法人须向用人单位确认。')
    if company=='杭州泰莫芯微电子科技有限公司' and '微波工程师' in title and '工艺工程师' in body[:300]:
        notes.append('页面岗位标题为微波工程师，正文起始岗位名称为工艺工程师；原样保留，具体岗位及任职要求须向招聘单位确认。')
    group_campaigns=[('浙江交投科教','浙江省交通投资集团'),('杭州润珹','华润置地'),('浙江银泰百货','银泰商业集团'),
                     ('浙江龙湖物业','龙湖集团'),('浙江碧桂园','碧桂园集团'),('利欧泵业','利欧集团')]
    for name,group in group_campaigns:
        if name in company and group in body:
            notes.append(f'平台发布企业为{company}，正文属于{group}统一招聘；具体岗位的签约法人须以用人单位确认。')
    if '子公司' in title:
        notes.append('标题明确为子公司岗位，若正文未指明签约法人，不将子公司岗位拆算为额外企业。')
    return notes

def text(nodes):
    return clean(' '.join(n.text_content() for n in nodes))

def fetch(url):
    request=urllib.request.Request(url,headers={'User-Agent':'RecruitmentKnowledgeCollector/1.0 (public academic recruitment notices)'})
    with urllib.request.urlopen(request,timeout=25) as response:
        if response.status!=200: raise ValueError('non-200')
        return response.read(5*1024*1024)

def parse_zju(raw,url):
    dom=html.fromstring(raw.decode('utf-8'))
    company=text(dom.xpath('//div[@class="zp-dept"]/a'))
    desc=[clean(n.text_content()) for n in dom.xpath('//p[@class="zp-dept-desc"]/span')]
    title=text(dom.xpath('//div[@class="zp-info-left"]/h4'))
    posted=text(dom.xpath('//p[@class="zp-info-right-time"]'))
    match=re.search(r'20\d{2}-\d{2}-\d{2}',posted)
    if not match: raise ValueError('missing_publication_date')
    published=match[0]
    if not START<=date.fromisoformat(published)<=END: raise ValueError('outside_date_window')
    if not company or not re.search(r'公司|集团|银行|事务所',company): raise ValueError('not_verified_enterprise_name')
    if re.search(r'高才|千才|人才服务|人才咨询|人力资源|人才科技|教育咨询|劳务|猎聘|前锦网络|君林浩海|北京月生|北京斯博特|逍源信息|易招招',company): raise ValueError('intermediary_or_ambiguous_employer')
    if re.search(r'分公司|支公司|分行|支行|分院|营业部|营销服务部|办事处',company): raise ValueError('branch_not_independent_company')
    if re.search(r'大学|学院|学校|医院|事业单位|公务员|教师',title): raise ValueError('non_enterprise_or_agency_notice')
    if re.search(r'创业实习|创业培训|创业合伙|校园代理',title): raise ValueError('non_standard_entrepreneurship_recruitment')
    if company=='北京智能爱尚生活科技有限公司': raise ValueError('non_standard_student_community_parttime')
    body_nodes=dom.xpath('//div[@class="zpgwxq"]')
    if not body_nodes: raise ValueError('missing_job_body')
    body=body_nodes[0]
    for tag in body.xpath('.//script|.//style'): tag.drop_tree()
    # Keep paragraph and table-cell boundaries; never fabricate missing requirements.
    for br in body.xpath('.//br'): br.tail='\n'+(br.tail or '')
    for node in body.xpath('.//p|.//div|.//tr|.//li|.//h4'):
        node.tail='\n'+(node.tail or '')
    content='\n'.join(clean(line) for line in body.text_content().splitlines() if clean(line))
    if company=='宁波中基汇程资源有限公司' and '中基宁波集团' in content:
        raise ValueError('duplicate_group_campaign_use_group_publisher')
    if len(content)<500: raise ValueError('insufficient_text')
    if not re.search(r'本科|硕士|博士|学历|专业|任职要求|任职资格|招聘对象|应聘条件|毕业生',content): raise ValueError('missing_candidate_requirements')
    if re.search(r'高校教师|博士后招聘|事业编制',title) and not re.search(r'公司|集团',title): raise ValueError('non_enterprise_recruitment')
    details=[clean(n.text_content()) for n in dom.xpath('//p[@class="zp-info-left-detail"]/span')]
    industry=desc[1] if len(desc)>1 else ''
    registered_location=desc[-1] if desc else ''
    work_location=details[1] if len(details)>1 else ''
    is_zhejiang=bool(re.search(r'浙江|杭州|宁波|温州|嘉兴|湖州|绍兴|金华|衢州|舟山|台州|丽水',work_location))
    tech_industry=bool(re.search(r'软件|信息技术|互联网|计算机',industry))
    tech_roles=bool(re.search(r'人工智能|算法|软件开发|后端|前端|大模型|机器学习|计算机|AI\b',title+'\n'+content,re.I))
    campus=bool(re.search(r'校招|校园|应届|毕业生|202[4-7]届',title+'\n'+content))
    brand=next((b for b in BRANDS if b in company or b in title),None)
    deadline=details[-1] if details and re.fullmatch(r'20\d{2}-\d{2}-\d{2}',details[-1]) else None
    links=sorted(set(body.xpath('.//a[starts-with(@href,"http")]/@href')))
    # Exclude tracking-heavy university/third-party links from the employer-link field.
    links=[link for link in links if 'zju.edu.cn' not in link]
    score=100*is_zhejiang+35*tech_industry+15*tech_roles+25*campus+30*bool(brand)
    return dict(company=company,title=title,published_date=published,date_evidence='页面.zp-info-right-time',
                source_url=url,source_host='www.career.zju.edu.cn',source_type='浙江大学官方就业平台企业招聘发布页',
                source_is_employer_website=False,industry=industry,company_location_as_published=registered_location,
                work_location=work_location,zhejiang_job_location_match=is_zhejiang,tech_industry_match=tech_industry,
                tech_role_keyword_match=tech_roles,campus_or_graduate_match=campus,
                preference_brand_match=brand,brand_note='仅偏好名单匹配，不代表权威企业排名',
                job_summary_fields=details,deadline_as_published=deadline,
                vacancy_status=('公告截止日期已过' if deadline and date.fromisoformat(deadline)<END else '未核实现时招聘状态'),
                employer_links_as_published=links,priority_score=score,body=content,
                source_quality_notes=quality_notes(company,title,content),
                crawled_at_utc=datetime.now(timezone.utc).isoformat(),raw_sha256=hashlib.sha256(raw).hexdigest())

def main(target=120):
    for name in ['raw','documents']: (OUT/name).mkdir(parents=True,exist_ok=True)
    discovery=OUT/'provenance/candidates.json'
    source=ROOT/'tmp/zju_candidates.json'
    if source.exists():
        discovery.parent.mkdir(parents=True,exist_ok=True)
        discovery.write_bytes(source.read_bytes())
    candidates=json.loads(discovery.read_text(encoding='utf-8'))
    if isinstance(candidates,dict): candidates=candidates.get('candidates',candidates.get('records',[]))
    prior_path=OUT/'collected.json'
    accepted=json.loads(prior_path.read_text(encoding='utf-8')) if prior_path.exists() else []
    done={r['source_url'] for r in accepted}; companies={company_key(r['company']) for r in accepted}
    rejected_path=OUT/'rejected.json'
    rejected=json.loads(rejected_path.read_text(encoding='utf-8')) if rejected_path.exists() else []
    invalid_reasons={'missing_publication_date','outside_date_window','not_verified_enterprise_name',
                     'intermediary_or_ambiguous_employer','branch_not_independent_company',
                     'non_enterprise_or_agency_notice','missing_job_body','insufficient_text',
                     'missing_candidate_requirements','non_enterprise_recruitment',
                     'duplicate_group_campaign_use_group_publisher',
                     'non_standard_entrepreneurship_recruitment','non_standard_student_community_parttime'}
    invalid_urls={r['url'] for r in rejected if r['reason'] in invalid_reasons}
    for i,candidate in enumerate(candidates):
        if len(companies)>=target: break
        url=candidate.get('url') or candidate.get('source_url')
        if not url:
            url='https://www.career.zju.edu.cn/jyxt/sczp/zpztgl/ckZpgwXq.zf?zpxxbh='+candidate['zpxxbh']
        if url in done or url in invalid_urls: continue
        listed_company=candidate.get('dwmc') or candidate.get('company')
        if listed_company and company_key(listed_company) in companies: continue
        try:
            raw=fetch(url); row=parse_zju(raw,url)
            key=company_key(row['company'])
            if key in companies: continue
            stem=re.sub(r'[<>:"/\\|?*]','_',row['company'])+'_'+row['published_date']
            raw_name=stem+'.html'; (OUT/'raw'/raw_name).write_bytes(raw)
            row['raw_file']='raw/'+raw_name
            row['document_file']='documents/'+stem+'.md'
            (OUT/row['document_file']).write_text(render(row),encoding='utf-8')
            accepted.append(row); done.add(url); companies.add(key)
            prior_path.write_text(json.dumps(accepted,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'accepted_companies':len(companies),'candidate':i+1,'zhejiang':sum(r['zhejiang_job_location_match'] for r in accepted)},ensure_ascii=True),flush=True)
            if len(companies)>=target: break
        except Exception as exc:
            rejected.append({'url':url,'reason':str(exc)[:180]})
        finally: time.sleep(.6)
    (OUT/'rejected.json').write_text(json.dumps(rejected,ensure_ascii=False,indent=2),encoding='utf-8')
    if len(companies)<target: raise RuntimeError(f'Only {len(companies)} companies; target {target} not achieved')
    fields=[k for k in accepted[0] if k!='body']
    manifest=[{k:v for k,v in row.items() if k!='body'} for row in accepted]
    (OUT/'sources.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    with (OUT/'sources.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(manifest)
    print(json.dumps({'complete':True,'companies':len(companies)},ensure_ascii=True),flush=True)

def render(row):
    return (f"# {row['company']}｜{row['title']}\n\n"
            f"平台发布企业：{row['company']}\n\n招聘公告发布时间：{row['published_date']}\n\n"
            f"发布渠道：{row['source_type']}（不是企业官网）\n\n原始链接：{row['source_url']}\n\n"
            f"页面所示企业地址：{row['company_location_as_published']}\n\n工作地点：{row['work_location']}\n\n"
            f"招聘状态：{row['vacancy_status']}。这是历史公告快照，不能据此认定当前仍在招聘。\n\n"
            f"来源所示岗位概况：{'；'.join(row['job_summary_fields'])}\n\n"
            + (f"来源质量说明：{'；'.join(row.get('source_quality_notes',[]))}\n\n" if row.get('source_quality_notes') else '')
            +
            f"## 招聘原文（自动提取，未由模型改写）\n\n{row['body']}\n")

def finalize(minimum=101):
    """Re-parse every local snapshot using final quality rules, then export catalogs."""
    rows=json.loads((OUT/'collected.json').read_text(encoding='utf-8'))
    good=[]; exclusions=[]; keys=set(); hashes=set()
    for old in rows:
        try:
            row=parse_zju((OUT/old['raw_file']).read_bytes(),old['source_url'])
            key=company_key(row['company']); digest=hashlib.sha256(row['body'].encode()).hexdigest()
            if key in keys or digest in hashes: raise ValueError('duplicate_company_or_body')
            row.update(raw_file=old['raw_file'],document_file=old['document_file'],crawled_at_utc=old['crawled_at_utc'])
            (OUT/row['document_file']).write_text(render(row),encoding='utf-8')
            good.append(row);keys.add(key);hashes.add(digest)
        except ValueError as exc:
            exclusions.append({'company':old['company'],'url':old['source_url'],'reason':str(exc)})
            for field in ['raw_file','document_file']:
                target=(OUT/old[field]).resolve()
                assert OUT.resolve() in target.parents
                target.unlink(missing_ok=True)
    assert len(good)>=minimum,f'Only {len(good)} qualified companies'
    (OUT/'collected.json').write_text(json.dumps(good,ensure_ascii=False,indent=2),encoding='utf-8')
    previous=OUT/'quality_exclusions.json'
    excluded=json.loads(previous.read_text(encoding='utf-8')) if previous.exists() else []
    previous.write_text(json.dumps(excluded+exclusions,ensure_ascii=False,indent=2),encoding='utf-8')
    manifest=[{k:v for k,v in row.items() if k!='body'} for row in good]
    (OUT/'sources.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    with (OUT/'sources.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(manifest[0]));writer.writeheader();writer.writerows(manifest)
    discovery=OUT/'provenance/candidates.json';discovery.parent.mkdir(exist_ok=True)
    if (ROOT/'tmp/zju_candidates.json').exists(): discovery.write_bytes((ROOT/'tmp/zju_candidates.json').read_bytes())
    print(json.dumps({'final_companies':len(good),'excluded_this_pass':len(exclusions)},ensure_ascii=True),flush=True)

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--target',type=int,default=120)
    parser.add_argument('--minimum',type=int,default=101)
    parser.add_argument('--finalize-only',action='store_true')
    args=parser.parse_args()
    finalize(args.minimum) if args.finalize_only else main(args.target)
