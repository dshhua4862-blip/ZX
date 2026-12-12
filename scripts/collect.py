#!/usr/bin/env python3
"""Free RSS collector. Discovery only: never claims source text was fact-checked."""
from __future__ import annotations
import hashlib, html, json, re, sys, time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/sources.json").read_text(encoding="utf-8"))
SEEN_PATH = ROOT / "state/seen.json"
OUT = ROOT / "output"
UTC = timezone.utc
MAX_FEED_BYTES = 10_000_000
NOW = datetime.now(UTC)

def iso_utc(value: datetime) -> str:
    """Serialize UTC timestamps in RFC 3339 form accepted by the ingest API."""
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
CUTOFF = NOW - timedelta(days=int(CONFIG.get("max_age_days", 7)))
CHINA_TERMS = re.compile(r"中国|我国|中方|北京|上海|中国队|中企|中资|国内|国家|全国|对华|涉华|华人")
CATEGORY_RULES = [
    ("国防科技公开信息", r"国防|军工|军用|武器装备|导弹|军民融合|国防科工"),
    ("半导体", r"芯片|半导体|集成电路|晶圆|光刻|存储器"),
    ("科技与人工智能", r"人工智能|大模型|\bAI\b|算法|算力|量子|机器人|智能制造"),
    ("航天航空", r"航天|航空|卫星|火箭|飞船|空间站|民航"),
    ("医疗与生命科学", r"医疗|医院|药物|疫苗|临床|疾病|生命科学|健康"),
    ("新能源与环境", r"新能源|光伏|风电|储能|电池|氢能|碳排放|生态环境"),
    ("农业与粮食安全", r"农业|粮食|种业|农产品|耕地|农机|畜牧"),
    ("制造业", r"制造业|工业|装备|工厂|产能|汽车|机床|工业软件"),
    ("经济金融与贸易", r"经济|金融|贸易|出口|进口|关税|央行|股市|外贸|投资"),
    ("教育与科学研究", r"教育|高校|大学|科研|研究院|论文|实验室|科学家"),
    ("文化与体育", r"文化|体育|电影|赛事|运动员|文旅|出版"),
    ("国际合作与外交", r"外交|中方|中国与|合作|峰会|联合国|国际会议|双边"),
]

def text_of(node):
    if node is None:
        return ""
    value = "".join(node.itertext())
    return re.sub(r"\s+", " ", html.unescape(value)).strip()

def child_text(node, names):
    for child in list(node):
        local = child.tag.rsplit("}", 1)[-1].lower()
        if local in names:
            if local == "link":
                href = child.attrib.get("href")
                if href:
                    return href.strip()
            return text_of(child)
    return ""

def parse_date(raw):
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            return None

def norm_title(value):
    return re.sub(r"[\W_]+", "", value.lower(), flags=re.UNICODE)[:240]

def category_for(title, summary, fallback):
    content = title + " " + summary
    for category, pattern in CATEGORY_RULES:
        if re.search(pattern, content, re.I):
            return category
    return fallback

def achievement_status(title, summary):
    content = title + " " + summary
    if re.search(r"计划|拟|将于|预计|有望|目标是|规划建设", content):
        return "未来计划"
    if re.search(r"正在建设|持续推进|加快推进|在建|试运行|开展试验|进入测试", content):
        return "进行中项目"
    if re.search(r"成功|实现|建成|投产|正式开通|正式上线|发布|突破|首个|首次", content):
        return "已实现成果"
    return "政策/事件"

def importance(title, summary, published, source_url=""):
    """Score substantive significance (0-100); freshness is a tie-break contribution, not the main signal."""
    content = title + " " + summary
    hours = max(0.0, (NOW - published).total_seconds() / 3600)
    planned = bool(re.search(r"计划|拟|将于|预计|有望|目标是|规划建设|拟于|将启动", content))
    underway = bool(re.search(r"正在建设|持续推进|加快推进|在建|试运行|开展试验|进入测试|建设中", content))
    completed = bool(re.search(r"成功|实现|建成|投产|正式开通|正式上线|发布|突破|首个|首次|完成|验收|打通|发射成功|首飞", content))

    strategy = 0
    if re.search(r"国务院|中共中央|中央政治局|中央经济工作会议|中央一号文件|国家战略|国家重大科技专项|国家级重大", content):
        strategy = 20
    elif re.search(r"国家发展改革委|国家发改委|中国人民银行|人民银行|工业和信息化部|工信部|财政部|商务部|科技部|国家卫健委|国家金融监督管理总局|中国证监会|国家部委|重大政策|重要部署|全国性", content):
        strategy = 18
    elif re.search(r"卫星星座|空间站|深空探测|载人航天|国家重大交通工程|高铁|铁路枢纽", content):
        strategy = 12
    elif re.search(r"国家|全国|部委|政策|规划|条例|办法", title):
        strategy = 8

    innovation = 0
    if re.search(r"填补.{0,8}空白|打破.{0,8}垄断|世界首个|全球首个|国际首创|重大突破|核心技术突破|首次实现|首台套|首艘|首架|首颗", content):
        innovation = 25
    elif re.search(r"技术突破|研制成功|验证成功|成功发射|成功下线|量产|临床试验|获批上市|自主研发|关键技术|卫星星座|空间站|深空探测|载人航天|科研团队发现|研究团队发现|科研成果|研究成果|新材料|新药研发", content):
        innovation = 18
    elif re.search(r"突破|建成|投产|发布|上线|开通|获批|研发|实验|试验|新成员|能力升级|开工|发现|首航|交付|竣工|投运|并网", content):
        innovation = 10

    impact = 0
    if re.search(r"万亿元|百亿元|重大项目|重大工程|大规模量产|规模化应用|重大订单|战略合作", content):
        impact = 20
    elif re.search(r"亿元|订单|签约|投资|产能|投产|开工|建成|出口|产业化|应用落地|跨境支付|互联互通", content):
        impact = 14
    elif re.search(r"科研成果|研究成果|新路径|重点任务|企业|产业|市场|产品|项目", title + " " + summary):
        impact = 8

    global_impact = 0
    if re.search(r"全球|世界|国际标准|国际组织|多国|国际合作|出口|海外市场|全球市场|跨境", content):
        global_impact = 10
    elif re.search(r"国际|国外|对外合作", content):
        global_impact = 5

    host = urlparse(source_url).hostname or ""
    if host.endswith(".gov.cn") or host == "gov.cn":
        reliability = 5
    elif host in {"www.xinhuanet.com", "xinhuanet.com", "www.news.cn", "news.cn", "www.chinanews.com.cn", "chinanews.com.cn"}:
        reliability = 4
    else:
        reliability = 2

    # Reward concrete institutional action, but do not treat future plans as completed results.
    action = 0
    formal_actor = bool(re.search(r"国务院|国家发展改革委|国家发改委|中国人民银行|人民银行|工信部|工业和信息化部|财政部|商务部|科技部|国家航天局|中国科学院|中国工程院|国家卫健委|证监会|国家金融监督管理总局|国家级科研机构", content))
    action_verb = bool(re.search(r"发布|印发|部署|出台|获批|启动|建成|投产|上线|开通|首飞|发射|突破|签约|完成|验收|打通|实现|升级|迎新成员|开工|发现|首航|交付|竣工|投运|并网", content))
    if formal_actor and action_verb:
        action = 10 if completed and not planned else 4 if planned else 7
    elif action_verb:
        action = 7 if completed and not planned else 3 if planned else 5
    elif underway:
        action = 3

    domain_bonus = 0
    if re.search(r"芯片|半导体|人工智能|大模型|量子|卫星|火箭|航空发动机|无人机|核聚变|基因|新药|高端装备|工业母机|储能|光伏|风电|种业|油菜|作物|育种|农业科技", content) and (action_verb or underway):
        domain_bonus = 5
    infrastructure_bonus = 8 if re.search(r"高铁|铁路|隧道|桥梁|水利枢纽|电网|港口|机场|交通枢纽", content) and action_verb else 0

    freshness = 10 if hours <= 24 else 7 if hours <= 72 else 4 if hours <= 168 else 0
    return min(100, strategy + innovation + impact + global_impact + reliability + freshness + action + domain_bonus + infrastructure_bonus)

def priority_level(score):
    if score >= 80:
        return "S级重大"
    if score >= 65:
        return "A级重要"
    if score >= 50:
        return "B级关注"
    return "C级一般"

def parse_feed_xml(xml_bytes):
    """Parse RSS/XML while tolerating common invalid HTML entities and XML control bytes."""
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError:
        text = None
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                text = xml_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = xml_bytes.decode("utf-8", errors="replace")
        text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", text)
        allowed_entities = {"amp", "lt", "gt", "apos", "quot"}
        text = re.sub(
            r"&([A-Za-z][A-Za-z0-9]+);",
            lambda match: match.group(0) if match.group(1) in allowed_entities else html.unescape(match.group(0)),
            text,
        )
        text = re.sub(r"&(?!#(?:[0-9]+|x[0-9A-Fa-f]+);|amp;|lt;|gt;|apos;|quot;)", "&amp;", text)
        text = re.sub(r'(<\?xml[^>]*encoding=["\x27])[^"\x27]+(["\x27])', r"\1UTF-8\2", text, count=1, flags=re.I)
        return ET.fromstring(text)


def get_items(xml_bytes, source, max_items):
    root = parse_feed_xml(xml_bytes)
    found = []
    for item in root.iter():
        local = item.tag.rsplit("}", 1)[-1].lower()
        if local not in ("item", "entry"):
            continue
        title = child_text(item, {"title"})
        link = child_text(item, {"link"})
        summary = child_text(item, {"description", "summary", "encoded", "content"})
        date_raw = child_text(item, {"pubdate", "published", "updated", "date"})
        published = parse_date(date_raw)
        if not title or not link or not published:
            continue
        parsed = urlparse(link)
        allowed = set(source["allowed_hosts"])
        if parsed.scheme != "https" or parsed.hostname not in allowed:
            continue
        if not re.match(source["article_path"], parsed.path):
            continue
        if published < CUTOFF or published > NOW + timedelta(hours=2):
            continue
        if not source.get("assume_china_related", False) and not CHINA_TERMS.search(title + " " + summary):
            continue
        found.append({
            "title": title[:300],
            "url": link,
            "summary": summary[:1200],
            "published_at": iso_utc(published),
            "source_name": source["name"],
            "category": category_for(title, summary, source["category"]),
            "achievement_status": achievement_status(title, summary),
            "importance_score": importance(title, summary, published, link),
            "verification_status": "待核验",
            "evidence_note": "来自RSS标题/摘要；尚未人工核对正文或进行多来源事实交叉验证。",
        })
        if len(found) >= max_items:
            break
    return found

def fetch_feed(source, attempts=3):
    """Fetch an RSS feed with bounded retries for transient network failures."""
    req = Request(
        source["url"],
        headers={
            "User-Agent": "ChinaResearchDeskFreeRSS/1.0",
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            with urlopen(req, timeout=25) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status}")
                data = response.read(MAX_FEED_BYTES + 1)
                if len(data) > MAX_FEED_BYTES:
                    raise RuntimeError(f"RSS feed exceeds {MAX_FEED_BYTES} byte safety limit")
                return data, attempt
        except HTTPError as exc:
            last_error = exc
            retryable = exc.code in (408, 425, 429, 500, 502, 503, 504)
            if not retryable or attempt == attempts:
                raise
        except (URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == attempts:
                raise
        delay = min(2 ** attempt, 8)
        print(f"Retrying RSS source {source['name']} after attempt {attempt}/{attempts}: {last_error}; wait {delay}s", file=sys.stderr)
        time.sleep(delay)
    raise last_error


def main():
    OUT.mkdir(exist_ok=True)
    SEEN_PATH.parent.mkdir(exist_ok=True)
    try:
        seen = json.loads(SEEN_PATH.read_text(encoding="utf-8"))
        if not isinstance(seen, dict):
            seen = {}
    except (FileNotFoundError, json.JSONDecodeError):
        seen = {}
    errors, collected = [], []
    feed_stats = []
    for source in CONFIG["feeds"]:
        try:
            data, attempts_used = fetch_feed(source)
            items = get_items(data, source, int(CONFIG.get("max_items_per_feed", 30)))
            added = 0
            for item in items:
                key = hashlib.sha256(norm_title(item["title"]).encode("utf-8")).hexdigest()
                if not key.strip() or key in seen:
                    continue
                seen[key] = item["published_at"]
                item["dedupe_key"] = key
                collected.append(item)
                added += 1
            feed_stats.append({"source": source["name"], "items_eligible": len(items), "new_items": added, "status": "ok", "attempts": attempts_used})
        except (HTTPError, URLError, TimeoutError, ET.ParseError, OSError, RuntimeError, ValueError) as exc:
            message = str(exc)[:240]
            errors.append({"source": source["name"], "error": message})
            feed_stats.append({"source": source["name"], "status": "failed", "error": message, "attempts": 3})
    collected.sort(key=lambda x: (x["published_at"], x["importance_score"]), reverse=True)
    # The website ingest endpoint accepts at most 100 items per batch.
    collected = collected[:100]
    # Keep dedupe state bounded to the most recent 120 days.
    seen = {key: date for key, date in seen.items() if date >= (NOW - timedelta(days=120)).isoformat()}
    SEEN_PATH.write_text(json.dumps(seen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    payload = {
        "generated_at": iso_utc(NOW),
        "timezone": "UTC",
        "local_schedule_timezone": "Asia/Singapore",
        "window_days": int(CONFIG.get("max_age_days", 7)),
        "items_count": len(collected),
        "verification_scope": "RSS discovery only; no claim of full-text fact verification",
        "feeds": feed_stats,
        "errors": errors,
        "items": collected,
    }
    (OUT / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# 免费RSS采集报告", "", f"- 生成时间（UTC）：{iso_utc(NOW)}", f"- 新增条目：{len(collected)}", f"- 失败来源：{len(errors)}", "- 事实核验状态：待核验（RSS线索不等于正文事实核验）", "", "## 来源运行情况", ""]
    for row in feed_stats:
        lines.append(f"- {row['source']}：{row['status']}，新增 {row.get('new_items', 0)} 条" + (f"；错误：{row.get('error')}" if row.get("error") else ""))
    lines += ["", "## 新增资讯", ""]
    for item in collected:
        lines += [f"### {item['title']}", f"- 日期：{item['published_at']}", f"- 分类：{item['category']}", f"- 来源：{item['source_name']}", f"- 优先级：{priority_level(item['importance_score'])}（{item['importance_score']}/100）", f"- 状态：{item['achievement_status']}；{item['verification_status']}", f"- 原文：{item['url']}", f"- 摘要：{item['summary'] or 'RSS未提供摘要'}", ""]
    (OUT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"feeds": len(feed_stats), "new_items": len(collected), "failed_feeds": len(errors)}, ensure_ascii=False))
    # A partial source outage should be visible, but should not discard valid results.
    if len(errors) == len(CONFIG["feeds"]):
        sys.exit("All RSS sources failed; see output/latest.json")

if __name__ == "__main__":
    main()
