import importlib.util
import unittest
from datetime import datetime, timezone, timedelta

SPEC = importlib.util.spec_from_file_location("collector", "scripts/collect.py")
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)

class CollectorTests(unittest.TestCase):
    def test_normalize_title(self):
        self.assertEqual(collector.norm_title("中国：AI，发展！"), collector.norm_title("中国 AI 发展"))

    def test_parse_rss_date(self):
        dt = collector.parse_date("Sun, 29 Nov 2026 08:00:00 +0800")
        self.assertIsNotNone(dt)
        self.assertEqual(collector.iso_utc(dt), "2026-11-29T00:00:00Z")

    def test_iso_utc_uses_z_suffix(self):
        dt = datetime(2026, 12, 1, 1, 2, 3, tzinfo=timezone.utc)
        self.assertEqual(collector.iso_utc(dt), "2026-12-01T01:02:03Z")

    def test_parse_invalid_date(self):
        self.assertIsNone(collector.parse_date("not-a-date"))

    def test_parse_feed_xml_tolerates_html_entities(self):
        xml = b'<rss><channel><item><title>Research &amp; Development</title><description>Policy&nbsp;update &amp progress</description></item></channel></rss>'
        root = collector.parse_feed_xml(xml)
        self.assertIsNotNone(root)


    def test_importance_weights_significance_above_recency(self):
        recent = collector.NOW - timedelta(hours=2)
        older = collector.NOW - timedelta(hours=48)
        major = collector.importance(
            "国家重大科技专项实现核心技术突破，全球首个成果落地",
            "重大工程规模化应用，签署百亿元订单",
            older,
            "https://www.gov.cn/example.html",
        )
        routine = collector.importance(
            "某企业召开日常工作会议",
            "介绍近期工作安排",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        self.assertGreater(major, routine)
        self.assertGreaterEqual(major, 80)

    def test_priority_levels(self):
        self.assertEqual(collector.priority_level(85), "S级重大")
        self.assertEqual(collector.priority_level(70), "A级重要")
        self.assertEqual(collector.priority_level(55), "B级关注")
        self.assertEqual(collector.priority_level(30), "C级一般")

    def test_category_rules(self):
        self.assertEqual(collector.category_for("国产芯片取得突破", "", "综合要闻"), "半导体")
        self.assertEqual(collector.category_for("中国高校发布研究成果", "", "综合要闻"), "教育与科学研究")
        self.assertEqual(collector.category_for("国家国防科工局发布工作信息", "", "综合要闻"), "国防科技公开信息")

    def test_achievement_status_does_not_overstate_plans(self):
        self.assertEqual(collector.achievement_status("项目计划明年投产", ""), "未来计划")
        self.assertEqual(collector.achievement_status("项目正在建设", ""), "进行中项目")
        self.assertEqual(collector.achievement_status("项目正式投产", ""), "已实现成果")

    def test_rejects_non_https_or_untrusted_article_links(self):
        source = {
            "name": "test", "category": "综合要闻",
            "allowed_hosts": ["www.chinanews.com.cn", "chinanews.com.cn"],
            "article_path": r"^/(?:[a-z]+/)?\d{4}/\d{2}-\d{2}/\d+\.shtml$"
        }
        base = '<rss><channel><item><title>中国科技新闻</title><description>中国科技</description><pubDate>Mon, 07 Dec 2026 01:03:06 GMT</pubDate><link>{}</link></item></channel></rss>'
        for url in [
            "http://www.chinanews.com.cn/gn/2026/11-29/123.shtml",
            "https://example.com/gn/2026/11-29/123.shtml",
            "https://www.chinanews.com.cn/",
        ]:
            self.assertEqual(collector.get_items(base.format(url).encode(), source, 10), [])


    def test_official_source_can_supply_china_context(self):
        source = {
            "name": "official", "category": "国防科技公开信息",
            "allowed_hosts": ["www.sastind.gov.cn"],
            "article_path": r"^/n\d+/n\d+/c\d+/content\.html$",
            "assume_china_related": True,
        }
        xml = '<rss><channel><item><title>国防科工局工作动态</title><description>开展工作交流</description><pubDate>Mon, 07 Dec 2026 01:03:06 GMT</pubDate><link>https://www.sastind.gov.cn/n10086200/n10086344/c10767342/content.html</link></item></channel></rss>'.encode("utf-8")
        self.assertEqual(len(collector.get_items(xml, source, 10)), 1)

    def test_accepts_valid_article_link(self):
        source = {
            "name": "test", "category": "综合要闻",
            "allowed_hosts": ["www.chinanews.com.cn", "chinanews.com.cn"],
            "article_path": r"^/(?:[a-z]+/)?\d{4}/\d{2}-\d{2}/\d+\.shtml$"
        }
        xml = '<rss><channel><item><title>中国科技新闻</title><description>中国科技</description><pubDate>Mon, 07 Dec 2026 01:03:06 GMT</pubDate><link>https://www.chinanews.com.cn/gn/2026/11-29/123.shtml</link></item></channel></rss>'.encode("utf-8")
        self.assertEqual(len(collector.get_items(xml, source, 10)), 1)

    def test_official_policy_deployment_reaches_watch_level_without_becoming_critical(self):
        recent = collector.NOW - timedelta(hours=3)
        score = collector.importance(
            "国家发改委部署明年重点任务 要求激活民间投资",
            "国家发展改革委召开全国发展和改革工作会议，研究部署年度重点任务。",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        self.assertGreaterEqual(score, 50)
        self.assertLess(score, 80)

    def test_strategic_aerospace_progress_is_not_underrated(self):
        recent = collector.NOW - timedelta(hours=5)
        score = collector.importance(
            "中国立体测绘卫星星座迎新成员 太空3D相机能力升级",
            "卫星星座新增成员，相关测绘能力得到升级。",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        self.assertGreaterEqual(score, 50)

    def test_future_policy_plan_scores_below_completed_policy_release(self):
        recent = collector.NOW - timedelta(hours=4)
        planned = collector.importance(
            "国家发改委计划出台新政策",
            "有关政策预计明年推出。",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        completed = collector.importance(
            "国家发改委发布重大政策",
            "相关政策正式发布并实施。",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        self.assertGreater(completed, planned)

    def test_routine_official_meeting_does_not_receive_critical_score(self):
        recent = collector.NOW - timedelta(hours=2)
        score = collector.importance(
            "某国家部门召开日常工作会议",
            "介绍近期工作安排并进行常规交流。",
            recent,
            "https://www.gov.cn/example.html",
        )
        self.assertLess(score, 65)

    def test_major_railway_project_is_at_least_watch_level(self):
        recent = collector.NOW - timedelta(hours=2)
        score = collector.importance(
            "广珠（澳）高铁鹤洲至横琴段正式开工",
            "重大交通基础设施项目正式开工建设。",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        self.assertGreaterEqual(score, 65)

    def test_agricultural_research_discovery_reaches_watch_level(self):
        recent = collector.NOW - timedelta(hours=2)
        score = collector.importance(
            "中国科研团队发现油菜多性状协同改良新路径",
            "科研团队发现作物育种方面的新路径。",
            recent,
            "https://www.chinanews.com.cn/example.shtml",
        )
        self.assertGreaterEqual(score, 50)

if __name__ == "__main__":
    unittest.main()
