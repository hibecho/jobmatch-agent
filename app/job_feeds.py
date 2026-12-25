"""只读职位数据源。配置由本机管理员维护，不接受浏览器任意指定 URL 或路径。"""
import html
import ipaddress
import json
import re
import socket
import time
from datetime import date
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from lxml import html as dom
from lxml.etree import ParserError

from app.jobs import split_ad

MAX_BYTES = 16 * 1024 * 1024
KINDS = {"FULL_TIME": "全职", "PART_TIME": "兼职", "INTERN": "实习", "INTERN_/_CO_OP": "实习",
         "INTERNSHIP": "实习", "全职": "全职", "兼职": "兼职", "实习": "实习"}


def _get(url, hosts):
    """先校验 DNS，再直连已校验地址，保留原始 TLS 域名和 Host，不跟随跳转。"""
    target = httpx.URL(url)
    host = target.host
    if (not isinstance(hosts, (list, tuple)) or host not in hosts or target.scheme != "https"
            or target.port not in (None, 443) or target.userinfo or not host):
        raise ValueError("只允许访问配置内的 HTTPS 域名")
    ips = [ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not ips or not all(ip.is_global and not ip.is_multicast for ip in ips):
        raise ValueError("目标必须是公网域名")
    with httpx.Client(trust_env=False, timeout=15, follow_redirects=False) as client:
        for attempt in range(3):
            ip = ips[attempt % len(ips)]
            try:
                with client.stream("GET", target.copy_with(host=str(ip)),
                                   headers={"Host": host, "User-Agent": "JobMatch/1.0",
                                            "Accept-Encoding": "identity"},
                                   extensions={"sni_hostname": host}) as response:
                    if response.status_code == 200:
                        data = bytearray()
                        for chunk in response.iter_bytes(chunk_size=65536):
                            if len(data) + len(chunk) > MAX_BYTES:
                                raise ValueError("招聘源响应超过安全上限")
                            data.extend(chunk)
                        return bytes(data).decode("utf-8-sig")
                    if response.status_code not in (502, 503, 504):
                        raise ValueError(f"来源 HTTP {response.status_code}，已停止采集")
            except (httpx.TimeoutException, httpx.NetworkError):
                pass
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise ValueError("招聘源不可用，已达到重试上限")


def _text(value):
    return " ".join(str(value or "").split())


def _plain(value):
    return _text(dom.fromstring(html.unescape(value)).text_content()) if _text(value) else ""


def _as_list(value):
    return value if isinstance(value, list) else [value]


_CITIES = {
    "shanghai":"上海", "beijing":"北京", "ningbo":"宁波", "hangzhou":"杭州",
    "guangzhou":"广州", "shenzhen":"深圳", "nanjing":"南京", "suzhou":"苏州",
    "chengdu":"成都", "wuhan":"武汉", "chongqing":"重庆", "tianjin":"天津",
    "xi'an":"西安", "xian":"西安", "xiamen":"厦门", "hefei":"合肥", "changsha":"长沙"
}


def _location(value):
    cities = [_CITIES[token] for token in re.findall("[a-z']+",value.lower()) if token in _CITIES]
    return cities[0] if len(set(cities)) == 1 else value


def _kind(row):
    labels = set()
    for value in [*_as_list(row.get("kind")), row["title"]]:
        text = _text(value).upper().replace("-", "_").replace(" ", "_")
        if text in KINDS:
            labels.add(KINDS[text])
        for word,kind in [(r"\bINTERN(?:SHIP)?\b|实习生", "实习"),
                          (r"\bFULL[ -]?TIME\b|全职","全职"),(r"\bPART[ -]?TIME\b|兼职","兼职")]:
            if re.search(word,_text(value),re.I):
                labels.add(kind)
    return labels.pop() if len(labels)==1 else ""


def _standard(row, *, legacy=False):
    title = _text(row.get("title"))
    company = _text(row.get("company"))
    url = _text(row.get("source_url") or row.get("source"))
    parsed = urlsplit(url)
    if not title or not company or parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
        raise ValueError("缺少岗位、公司或有效来源 URL")
    ident = row.get("source_job_id") or row.get("job_id") or row.get("id")
    city = _text(row.get("city"))
    if not legacy:
        city = _location(city)
    if type(ident) not in (str,int) or not _text(ident):
        raise ValueError("岗位缺少来源编号，请补充 source_job_id")
    daily = row.get("daily")
    if daily is not None and (type(daily) is not int or daily < 0):
        raise ValueError("日薪须为非负整数或空值")
    end = row.get("deadline")
    if end:
        end = date.fromisoformat(str(end)[:10]).isoformat()
    status = _text(row.get("status", "ACTIVE")).upper()
    if status not in ("ACTIVE", "CLOSED", "UNKNOWN"):
        status = "UNKNOWN"
    skills = row.get("skills") or []
    if isinstance(skills, str):
        skills = re.split(r"[,，、;；]", skills)
    if not isinstance(skills, list) or not all(isinstance(x, str) for x in skills):
        raise ValueError("技能字段格式无效")
    return {**{k:row[k] for k in ("line", "kind_source", "kind_evidence", "field_lines", "bonus",
                                  "project_requirements", "published") if k in row},
            "source_job_id": str(ident), "source_url": url, "title": title, "company": company,
            "city": city, "kind": row.get("kind", "") if legacy else _kind(row),
            "daily": daily, "deadline": end or None,
            "skills": list(dict.fromkeys(_text(s) for s in skills if _text(s))),
            "description": _text(row.get("description"))[:12000], "status": status}


def _export(source):
    if source.get("path"):
        path = Path(source["path"])
        if path.suffix.lower() != ".json" or not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError("需要不超过 16 MiB 的本地 JSON 文件")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    else:
        data = json.loads(_get(source["url"], source["allowed_hosts"]))
    if isinstance(data, dict):
        data = data["jobs"]
    if not isinstance(data, list):
        raise ValueError("需要 JSON 岗位数组")
    legacy = {}
    for item in data:
        if "body" in item and "source_url" in item:
            for job in split_ad(item):
                legacy[job.job_id] = job.model_dump(mode="json")
        else:
            yield item
    yield from legacy.values()


def _board(source):
    board, company = source["board"], source["company"]
    if not re.fullmatch(r"[\w-]+", board, re.ASCII):
        raise ValueError("无效招聘站点编号")
    if source["type"] == "greenhouse":
        host = "boards-api.greenhouse.io"
        data = json.loads(_get(f"https://{host}/v1/boards/{board}/jobs?content=true", [host]))
        for j in data["jobs"]:
            labels = [field.get("value") for field in (j.get("metadata") or [])
                      if _text(field.get("name")).casefold() in (
                          "job type","employment type","commitment","职位类型","工作类型","用工性质")]
            yield dict(id=j["id"], company=company, title=j["title"], source_url=j["absolute_url"],kind=labels,
                       city=(j.get("location") or {}).get("name"), description=_plain(j.get("content")))
    else:
        host = "api.eu.lever.co" if source.get("region") == "eu" else "api.lever.co"
        data = json.loads(_get(f"https://{host}/v0/postings/{board}?mode=json", [host]))
        for j in data:
            cat = j.get("categories") or {}
            yield dict(id=j["id"], company=company, title=j["text"], source_url=j["hostedUrl"],
                       city=cat.get("location"), kind=cat.get("commitment"),
                       description=j.get("descriptionPlain") or _plain(j.get("description")))


def _objects(node):
    if isinstance(node, list):
        for item in node:
            yield from _objects(item)
    elif isinstance(node, dict):
        if "JobPosting" in _as_list(node.get("@type")):
            yield node
        for key in ("@graph", "itemListElement", "item", "mainEntity"):
            if key in node:
                yield from _objects(node[key])


def _jsonld(page, url):
    for text in page.xpath('//script[@type="application/ld+json"]/text()'):
        for j in _objects(json.loads(text)):
            org = j.get("hiringOrganization") or {}
            ident = j.get("identifier")
            if isinstance(ident,dict):
                ident = ident.get("value")
            locations = _as_list(j.get("jobLocation"))
            place = locations[0] if len(locations) == 1 and locations[0] else {}
            address = place.get("address") or {}
            payment = j.get("baseSalary") or {}
            daily = None
            if isinstance(payment, dict) and payment.get("currency") == "CNY":
                value = payment.get("value")
                if isinstance(value, dict) and value.get("unitText") == "DAY":
                    daily = value.get("minValue", value.get("value"))
                    if isinstance(daily, float) and daily.is_integer():
                        daily = int(daily)
                    if type(daily) is not int:
                        daily = None
            yield dict(title=j["title"], company=org["name"], source_url=urljoin(url,j.get("url") or url),
                       source_job_id=ident or (urljoin(url,j["url"]) if j.get("url") else None),
                       city=address.get("addressLocality") if isinstance(address,dict) else "",
                       kind=j.get("employmentType"), deadline=j.get("validThrough"), daily=daily,
                       description=_plain(j.get("description")), published=j.get("datePosted",""))


def _zju(page, url):
    fields = [_text(n.text_content()) for n in page.xpath('//p[@class="zp-info-left-detail"]/span')]
    bodies = page.xpath('//div[@class="zpgwxq"]')
    if not bodies:
        return
    body = bodies[0]
    for node in body.xpath(".//script|.//style"):
        node.drop_tree()
    for node in body.xpath(".//p|.//li|.//br|.//div|.//tr"):
        node.tail = "\n" + (node.tail or "")
    ad = dict(company=_text(page.xpath('string(//div[@class="zp-dept"]/a)')), source_url=url,
              title=_text(page.xpath('string(//div[@class="zp-info-left"]/h4)')),
              work_location=fields[1] if len(fields)>1 else "", job_summary_fields=fields,
              deadline_as_published=fields[-1] if fields else "", body=body.text_content())
    for job in split_ad(ad):
        yield job.model_dump(mode="json")


def _pages(source):
    url, hosts = source["url"], source["allowed_hosts"]
    pattern = re.compile(source["link_pattern"]) if source.get("link_pattern") else None
    limit = min(50,max(1,int(source.get("max_pages",10))))
    parser = _jsonld if source["type"]=="jsonld" else _zju
    root = dom.fromstring(_get(url,hosts))
    yield from parser(root,url)
    if pattern:
        seen = {url}
        for href in root.xpath("//a/@href"):
            target = urldefrag(urljoin(url, href))[0]
            if (target in seen or urlsplit(target).hostname not in hosts or not pattern.search(target)):
                continue
            time.sleep(max(1.0,float(source.get("interval_seconds",2))))
            yield from parser(dom.fromstring(_get(target, hosts)),target)
            seen.add(target)
            if len(seen)-1 >= limit:
                break


def fetch(source: dict) -> list[dict]:
    """只返回显式发现的数据。空集、失败和未出现的记录均不能作为下架依据。"""
    if source.get("enabled") is False:
        return []
    adapters = {"greenhouse":_board, "lever":_board, "export":_export, "jsonld":_pages, "zju":_pages}
    try:
        adapter = adapters[source["type"]]
        result = {}
        for raw in adapter(source):
            row = _standard(raw,legacy="job_id" in raw and "source" in raw)
            key = row["source_job_id"]
            if key in result and result[key] != row:
                raise ValueError("来源重复编号内容冲突，已取消本批次")
            result[key] = row
        return list(result.values())
    except (KeyError, TypeError, AttributeError, IndexError, OSError, httpx.HTTPError, httpx.InvalidURL,
            json.JSONDecodeError, ParserError, re.error, RecursionError) as error:
        raise ValueError("来源配置、连接或响应异常：" + type(error).__name__) from None
