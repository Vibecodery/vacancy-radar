"""Тесты парсеров Work.ua, robota.ua и OLX."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock

from app.config import Settings
from app.core.http import SiteError
from app.parsers.olx import OlxParser, olx_utc_to_local
from app.parsers.rabota import RabotaParser, format_salary
from app.parsers.workua import WorkUaParser


class TestWorkUaParser(unittest.TestCase):
    def test_extract_company_time_salary_range_and_no_trailing_slash(self) -> None:
        html = """
        <div id="pjax-job-list">
          <div class="card">
            <h2><a href="/jobs/123456" title="Python Dev, вакансія від 30 листопада 2026">Python Dev</a></h2>
            <div class="text-indent">
              <span class="glyphicon glyphicon-hryvnia-fill"></span>
              <span>40 000 – 65 000 грн</span>
            </div>
            <div class="text-indent">
              <span class="glyphicon glyphicon-company"></span>
              <span class="mr-xs"><span class="strong-600">NDA Recruitment</span>, Агенція</span> VIP
            </div>
            <div class="text-indent">
              <span class="glyphicon glyphicon-map-marker"></span>
              <span>Київ</span>
            </div>
            <p class="ellipsis">FastAPI, PostgreSQL</p>
            <time datetime="2026-12-03 10:00:00">2 год. тому</time>
          </div>
        </div>
        """
        vacs = WorkUaParser()._extract(html)
        self.assertEqual(len(vacs), 1)
        v = vacs[0]
        self.assertEqual(v.id, "123456")
        self.assertEqual(v.company, "NDA Recruitment")
        self.assertEqual(v.salary, "40 000 – 65 000 грн")
        self.assertEqual(v.published, "2 год. тому")

    def test_urls_multicity_and_unknown(self) -> None:
        s = Settings(
            keywords=["python", "backend"],
            cities=["Киев", "НеизвестныйГород", "удалённо"],
            no_experience=True,
            disability=False,
        )
        urls = WorkUaParser()._urls(s)
        url_strs = [u for u, _ in urls]
        self.assertIn("https://www.work.ua/jobs-kyiv-python/?experience=1", url_strs)
        self.assertIn("https://www.work.ua/jobs-python/?experience=1", url_strs)
        self.assertIn("https://www.work.ua/jobs-remote-python/?experience=1", url_strs)

        # Составные города (Кривой Рог и т.д.) используют ?region=ID&search=...
        s_kr = Settings(keywords=["водій"], cities=["Кривой Рог"], no_experience=False, disability=False)
        kr_urls = [u for u, _ in WorkUaParser()._urls(s_kr)]
        self.assertEqual(kr_urls, ["https://www.work.ua/jobs/?region=134&search=%D0%B2%D0%BE%D0%B4%D1%96%D0%B9"])

        # Вся Украина без ключевых слов использует /jobs-ukraine/ (а не пустой каталог /jobs/)
        s_all = Settings(keywords=[], cities=[], no_experience=False, disability=False)
        all_urls = [u for u, _ in WorkUaParser()._urls(s_all)]
        self.assertEqual(all_urls, ["https://www.work.ua/jobs-ukraine/"])

    def test_new_filters_and_agency_skip_and_chat_badge(self) -> None:
        s = Settings(
            keywords=["python"],
            cities=["Киев"],
            no_experience=True,
            no_cv=True,
            students=True,
            reservation=True,
            has_phone=True,
            no_agencies=True,
            employment=["полная", "гибрид"],
            disability=False,
        )
        urls = [u for u, _ in WorkUaParser()._urls(s)]
        self.assertEqual(len(urls), 1)
        for param in ("experience=1", "noresume=1", "student=1", "deferment=1", "has_phone=1", "employment=74", "hybrid=1"):
            self.assertIn(param, urls[0])

        html = """
        <div id="pjax-job-list">
          <div class="card">
            <h2><a href="/jobs/111/">Agency Job</a></h2>
            <div class="text-indent"><span class="glyphicon glyphicon-company"></span><span class="strong-600">HR Agency</span>, Агенція</div>
          </div>
          <div class="card">
            <h2><a href="/jobs/222/">Direct Job</a></h2>
            <div class="text-indent"><span class="glyphicon glyphicon-company"></span><span class="strong-600">Direct Co</span></div>
            <div class="text-indent"><span class="glyphicon glyphicon-messenger-connect"></span>Зв’язок: Чат</div>
          </div>
        </div>
        """
        vacs = WorkUaParser()._extract(html, skip_agencies=True)
        self.assertEqual(len(vacs), 1)
        self.assertEqual(vacs[0].id, "222")
        self.assertIn("💬 Чат", vacs[0].employment)


class TestRabotaParser(unittest.IsolatedAsyncioTestCase):
    def test_format_salary_preserves_amount_with_comment(self) -> None:
        self.assertEqual(format_salary(50000, 0, 50000, "+ КПЕ"), "50 000 грн (+ КПЕ)")
        self.assertEqual(format_salary(40000, 70000, 0, "на руки"), "40 000 – 70 000 грн (на руки)")
        self.assertEqual(format_salary(0, 0, 0, "За рівнем компетенції"), "За рівнем компетенції")
        self.assertEqual(format_salary(10000, 0, 0, "винагорода 10000"), "винагорода 10000")

    def test_build_queries_per_keyword_multicity_and_global_remote(self) -> None:
        s = Settings(keywords=["python", "backend"], cities=["Киев", "Львов", "удалённо"])
        plan = RabotaParser()._build_queries(s)
        self.assertIn(("python", 1, False), plan)
        self.assertIn(("python", 2, False), plan)
        self.assertIn(("python", None, True), plan)
        self.assertIn(("backend", 1, False), plan)

        f_off = RabotaParser._gql_filter("", 9, [], Settings(no_military=False))
        f_on = RabotaParser._gql_filter("", 9, [], Settings(no_military=True))
        self.assertEqual(f_off["militaryVacancyDisplayMode"], "APPENDED")
        self.assertEqual(f_on["militaryVacancyDisplayMode"], "EXCLUDED")

    async def test_graphql_error_triggers_rest_fallback(self) -> None:
        s = Settings(keywords=["python"], cities=["Киев"], no_experience=False, disability=False)
        fetcher = AsyncMock()
        fetcher.post_json.return_value = {"data": None, "errors": [{"message": "Schema error"}]}
        fetcher.get_json.return_value = {
            "documents": [
                {
                    "id": 777,
                    "name": "Python REST Fallback",
                    "notebookId": 10,
                    "companyName": "RestCo",
                    "cityName": "Київ",
                    "salary": 55000,
                }
            ]
        }
        vacs = await RabotaParser().parse(fetcher, s)
        self.assertEqual(len(vacs), 1)
        self.assertEqual(vacs[0].id, "777")
        self.assertEqual(vacs[0].salary, "55 000 грн")


class TestOlxParser(unittest.TestCase):
    def test_ignores_second_recommendation_grid_and_parses_fields(self) -> None:
        html = """
        <div data-testid="listing-grid">
          <div data-cy="l-card" id="898644373">
            <a href="https://rarog.olx.ua/uk/home/"></a>
            <a data-testid="card-title-link" href="/uk/obyavlenie/rabota/programst-bekend-IDYOCs5.html">
              <h4>Програміст, бекенд-розробник</h4>
            </a>
            <p><a href="https://rarog.olx.ua/uk/home/">427-й полк Рарог</a></p>
            <p>50 000 - 70 000 грн.</p>
            <p>за місяць</p>
            <p>Київ , Шевченківський</p>
            <p>Повна зайнятість</p>
            <p>Гнучкий графік</p>
            <p>Сьогодні о 11:53</p>
          </div>
          <div data-cy="l-card" id="777">
            <a data-testid="card-title-link" href="/uk/obyavlenie/kniga-python-ID123.html">Книга Python</a>
            <p>Київ</p>
          </div>
        </div>
        <div data-testid="listing-grid">
          <div data-cy="l-card" id="9999999">
            <a data-testid="card-title-link" href="/uk/obyavlenie/rabota/vantazhnik-IDBAD.html">Вантажник рекомендація</a>
            <p>Постійна робота</p>
          </div>
        </div>
        """
        vacs = OlxParser()._extract_html(html)
        self.assertEqual(len(vacs), 1)
        v = vacs[0]
        self.assertEqual(v.company, "427-й полк Рарог")
        self.assertEqual(v.salary, "50 000 - 70 000 грн. за місяць")
        self.assertEqual(v.city, "Київ")
        self.assertEqual(v.published, olx_utc_to_local("Сьогодні о 11:53"))

    def test_olx_utc_to_local_timezone_conversion(self) -> None:
        kyiv = timezone(timedelta(hours=2))
        now = datetime(2026, 12, 4, 21, 55, tzinfo=timezone.utc)
        self.assertEqual(olx_utc_to_local("Сьогодні о 21:35", now_utc=now, local_tz=kyiv), "Сьогодні о 23:35")
        # Переход через полночь: 22:30 UTC (00:30 Киев след. дня)
        now_night = datetime(2026, 12, 4, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(olx_utc_to_local("Сьогодні о 22:15", now_utc=now_night, local_tz=kyiv), "Сьогодні о 00:15")
        self.assertEqual(olx_utc_to_local("Сьогодні о 20:15", now_utc=now_night, local_tz=kyiv), "Вчора о 22:15")
        # Переход через полночь UTC: 00:30 UTC (02:30 Киев), «Вчора о 23:15» UTC = «Сьогодні о 01:15» Киев
        now_after = datetime(2026, 12, 5, 0, 30, tzinfo=timezone.utc)
        self.assertEqual(olx_utc_to_local("Вчора о 23:15", now_utc=now_after, local_tz=kyiv), "Сьогодні о 01:15")
        # Даты без времени остаются как есть
        self.assertEqual(olx_utc_to_local("11 листопада 2026 р.", now_utc=now, local_tz=kyiv), "11 листопада 2026 р.")

    def test_plain_text_company_not_confused_with_city(self) -> None:
        html = """
        <div data-testid="listing-grid">
          <div data-cy="l-card" id="12345">
            <a data-testid="card-title-link" href="/uk/obyavlenie/rabota/ohrana-ID123.html">Охоронник</a>
            <p>A1 SECURITY GROUP</p>
            <p>9 000 - 11 000 грн.</p>
            <p>за місяць</p>
            <p>Київ , Голосіївський</p>
            <p>Часткова зайнятість</p>
            <p>Сьогодні о 07:38</p>
          </div>
        </div>
        """
        vacs = OlxParser()._extract_html(html)
        self.assertEqual(len(vacs), 1)
        self.assertEqual(vacs[0].company, "A1 SECURITY GROUP")
        self.assertEqual(vacs[0].city, "Київ")

    def test_skips_promoted_rotating_top_ads(self) -> None:
        html = """
        <div data-testid="listing-grid">
          <div data-cy="l-card" id="111">
            <a data-testid="card-title-link" href="/uk/obyavlenie/rabota/old-top-ID111.html?search_reason=search%7Cpromoted">Старое ТОП объявление</a>
            <p>Запоріжжя</p>
            <p>11 листопада 2026 р.</p>
          </div>
          <div data-cy="l-card" id="222">
            <a data-testid="card-title-link" href="/uk/obyavlenie/rabota/fresh-ID222.html?search_reason=search%7Corganic">Свежая органическая вакансия</a>
            <p>Запоріжжя</p>
            <p>Сьогодні о 19:50</p>
          </div>
        </div>
        """
        vacs = OlxParser()._extract_html(html)
        self.assertEqual(len(vacs), 1)
        self.assertEqual(vacs[0].id, "222")

    def test_empty_first_grid_and_newest_sort(self) -> None:
        html = '<div data-testid="listing-grid"></div><div data-testid="listing-grid"><div data-cy="l-card" id="1"></div></div>'
        self.assertEqual(OlxParser()._extract_html(html), [])

        s = Settings(keywords=["python"], cities=["Киев"], no_experience=False, disability=False)
        urls = OlxParser()._urls(s)
        self.assertTrue(all("search%5Border%5D=created_at:desc" in u for u in urls))

        s_rich = Settings(
            keywords=[],
            cities=["Запорожье"],
            no_experience=True,
            no_cv=True,
            disability=True,
            students=True,
            employment=["частичная"],
        )
        rich_urls = OlxParser()._urls(s_rich)
        self.assertTrue(rich_urls)
        u0 = rich_urls[0]
        self.assertIn("search%5Bfilter_enum_mandatory_cv%5D%5B0%5D=optional", u0)
        self.assertIn("search%5Bfilter_enum_suitable%5D%5B0%5D=for_disabled", u0)
        self.assertIn("search%5Bfilter_enum_suitable%5D%5B1%5D=for_students", u0)
        self.assertIn("search%5Bfilter_enum_job_type%5D%5B0%5D=part_time", u0)
