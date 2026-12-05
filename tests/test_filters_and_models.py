"""Тесты доменных моделей, фильтрации, безопасности URL и расчёта зарплат."""

from __future__ import annotations

from datetime import datetime
import unittest

from app.config import Settings, is_quiet_now
from app.core.filters import allowed, is_medical_vacancy, is_military_vacancy, salary_uah
from app.core.models import Vacancy


class TestModelsAndSecurity(unittest.TestCase):
    def test_url_sanitization_blocks_xss_and_invalid_schemes(self) -> None:
        v_bad = Vacancy(source="olx", id="1", title="Dev", url="javascript:alert(1)")
        self.assertEqual(v_bad.url, "")

        v_rel = Vacancy(source="olx", id="2", title="Dev", url="/jobs/123/")
        self.assertEqual(v_rel.url, "")

        v_space = Vacancy(source="olx", id="2b", title="Dev", url="https://www.olx.ua/bad url/1")
        self.assertEqual(v_space.url, "")

        v_ok = Vacancy(source="workua", id="3", title="Dev", url="https://www.work.ua/jobs/123/")
        self.assertEqual(v_ok.url, "https://www.work.ua/jobs/123/")

    def test_content_hash_and_cross_hash(self) -> None:
        v1 = Vacancy(source="workua", id="10", title="Python Dev", url="https://x/1", company="Acme")
        v2 = Vacancy(source="rabota", id="20", title="python - dev", url="https://y/2", company="«ACME»")
        self.assertEqual(v1.cross_hash, v2.cross_hash)

        # Короткие общие заголовки без компании с разными id не схлопываются, а cross_hash пуст
        o1 = Vacancy(source="olx", id="100", title="Python Dev", url="https://x/1", company="")
        o2 = Vacancy(source="olx", id="200", title="Python Dev", url="https://x/2", company="")
        self.assertNotEqual(o1.content_hash, o2.content_hash)
        self.assertEqual(o1.cross_hash, "")

        # Длинные дубли спамеров на OLX без компании (отличается только запятая и id) схлопываются
        s1 = Vacancy(
            source="olx", id="942957377",
            title="Потрібний різноробочий, є бронювання зарплата от 20000гр",
            url="https://x/1", city="Запоріжжя", salary="20 000 - 40 000 грн.",
        )
        s2 = Vacancy(
            source="olx", id="942957682",
            title="Потрібний різноробочий, є бронювання, зарплата от 20000гр",
            url="https://x/2", city="Запоріжжя", salary="20 000 - 40 000 грн.",
        )
        self.assertEqual(s1.content_hash, s2.content_hash)


class TestFilters(unittest.TestCase):
    def test_ru_uk_keyword_and_exclude_matching(self) -> None:
        s = Settings(
            keywords=["python", "backend", "разработчик"],
            exclude=["senior", "1С", "продажи"],
            cities=["Киев", "удалённо"],
        )
        self.assertTrue(
            allowed(Vacancy(source="rabota", id="1", title="Розробник ПЗ", url="https://x/1", city="Київ"), s)
        )
        self.assertTrue(
            allowed(Vacancy(source="olx", id="2", title="Бекенд-інженер", url="https://x/2", city="Київ"), s)
        )
        self.assertTrue(
            allowed(Vacancy(source="rabota", id="3", title="Back-end engineer", url="https://x/3", city="Київ"), s)
        )
        self.assertFalse(
            allowed(Vacancy(source="workua", id="4", title="1C-розробник", url="https://x/4", city="Київ"), s)
        )
        self.assertFalse(
            allowed(Vacancy(source="workua", id="5", title="Розробник відділу продажів", url="https://x/5", city="Київ"), s)
        )

    def test_short_token_boundaries(self) -> None:
        s_go = Settings(keywords=["go"], exclude=[], cities=[])
        self.assertFalse(allowed(Vacancy(source="w", id="1", title="Python Django Developer", url="https://x/1"), s_go))
        self.assertFalse(allowed(Vacancy(source="w", id="2", title="Google Ads Manager", url="https://x/2"), s_go))
        self.assertTrue(allowed(Vacancy(source="w", id="3", title="Middle Go Developer", url="https://x/3"), s_go))

        s_java = Settings(keywords=["java"], exclude=[], cities=[])
        self.assertFalse(allowed(Vacancy(source="w", id="4", title="JavaScript Developer", url="https://x/4"), s_java))
        self.assertTrue(allowed(Vacancy(source="w", id="5", title="Junior Java Developer", url="https://x/5"), s_java))

        s_cs = Settings(keywords=["c#"], exclude=[], cities=[])
        self.assertTrue(allowed(Vacancy(source="w", id="6", title="C# Backend developer", url="https://x/6"), s_cs))
        self.assertFalse(allowed(Vacancy(source="w", id="7", title="C++ developer", url="https://x/7"), s_cs))

    def test_cities_and_ukrainian_remote(self) -> None:
        s = Settings(keywords=[], exclude=[], cities=["Кропивницкий", "Кривой Рог", "удалённо"])
        self.assertTrue(allowed(Vacancy(source="w", id="1", title="Dev", url="https://x/1", city="Кропивницький"), s))
        self.assertTrue(allowed(Vacancy(source="w", id="2", title="Dev", url="https://x/2", city="Кривий Ріг"), s))
        self.assertTrue(allowed(Vacancy(source="w", id="3", title="Dev", url="https://x/3", city="Віддалена робота"), s))
        self.assertFalse(allowed(Vacancy(source="w", id="4", title="Dev", url="https://x/4", city="Львів"), s))
        self.assertFalse(allowed(Vacancy(source="w", id="5", title="Dev", url="https://x/5", city="Вся Україна"), s))

        # Смешанная латиница/кириллица («Cумы» с латинской C, «Bинница» с латинской B) автонормализуется
        s_hom = Settings(keywords=[], exclude=[], cities=["Cумы", "Bинница"])
        self.assertTrue(allowed(Vacancy(source="w", id="6", title="Продавець", url="https://x/6", city="Суми"), s_hom))
        self.assertTrue(allowed(Vacancy(source="w", id="7", title="Продавець", url="https://x/7", city="Вінниця"), s_hom))
        applied = s_hom.apply_updates({"cities": ["Cумы", "Kиев", "Sumy"], "keywords": ["Python", "C++"]})
        self.assertEqual(applied["cities"], ["Сумы", "Киев", "Sumy"])
        self.assertEqual(applied["keywords"], ["Python", "C++"])

        s_all = Settings(keywords=[], exclude=[], cities=["Киев", "вся Украина"])
        self.assertTrue(allowed(Vacancy(source="w", id="6", title="Dev", url="https://x/6", city="Вся Україна"), s_all))

    def test_salary_parsing_and_quiet_hours(self) -> None:
        s = Settings(keywords=[], exclude=[], cities=[], usd_rate=40.0, eur_rate=45.0, salary_min=50000.0)
        self.assertEqual(salary_uah("40 000 – 70 000 грн", s), 70000.0)
        self.assertAlmostEqual(salary_uah("45 353.81 грн.", s) or 0, 45353.81)
        self.assertEqual(salary_uah("$1.5k", s), 60000.0)
        self.assertEqual(salary_uah("2,5 тис грн", s), 2500.0)
        self.assertEqual(salary_uah("$50 / week", s), 2000.0)
        # Двухвалютная строка не должна умножать гривны на курс USD
        self.assertEqual(salary_uah("180 000 – 225 000 грн (4000 - 5000 USD)", s), 225000.0)
        self.assertTrue(allowed(Vacancy(source="w", id="1", title="Dev", url="https://x/1", salary="40 000 – 60 000 грн"), s))
        self.assertFalse(allowed(Vacancy(source="w", id="2", title="Dev", url="https://x/2", salary="30 000 – 45 000 грн"), s))

        s_night = Settings(quiet_enabled=True, quiet_start="23:00", quiet_end="08:00")
        self.assertTrue(is_quiet_now(s_night, datetime(2026, 12, 4, 23, 30)))
        self.assertTrue(is_quiet_now(s_night, datetime(2026, 12, 5, 3, 15)))
        self.assertFalse(is_quiet_now(s_night, datetime(2026, 12, 5, 8, 0)))

    def test_no_military_filter_blocks_military_and_keeps_civilian(self) -> None:
        s_on = Settings(keywords=[], exclude=[], cities=[], no_military=True)
        s_off = Settings(keywords=[], exclude=[], cities=[], no_military=False)

        military_cases = [
            Vacancy(source="olx", id="1", title="Водій військовий (ЗСУ)", url="https://x/1"),
            Vacancy(source="olx", id="2", title="Кухар до Сил ТрО", company="Центр рекрутингу Сил територіальної оборони", url="https://x/2"),
            Vacancy(source="olx", id="3", title="Бойовий медик 55 бригада", url="https://x/3"),
            Vacancy(source="olx", id="4", title="Старший технік роти 422 ОП БпС \"Luftwaffe\"", url="https://x/4"),
            Vacancy(source="olx", id="5", title="Програміст", company="427-й полк Рарог", url="https://x/5"),
            Vacancy(source="workua", id="6", title="Backend developer, військовослужбовець", url="https://x/6"),
            Vacancy(source="workua", id="7", title="Такелажник", company="Військова частина А5148", url="https://x/7"),
            Vacancy(source="workua", id="8", title="Інженер зв'язку", company="Служба підтримки ЦРУА", url="https://x/8"),
            Vacancy(source="rabota", id="9", title="Розробник ПЗ", company="Лава 2-го корпусу НГУ, Хартія ПБС", url="https://x/9"),
            Vacancy(source="olx", id="10", title="Номер обслуги міномету", url="https://x/10"),
        ]
        for vac in military_cases:
            self.assertTrue(is_military_vacancy(vac), f"Should detect military: {vac.title} | {vac.company}")
            self.assertFalse(allowed(vac, s_on), f"Should block military: {vac.title}")
            self.assertTrue(allowed(vac, s_off), f"Should allow when no_military=False: {vac.title}")

        civilian_cases = [
            Vacancy(source="olx", id="101", title="Електромонтажник на підстанцію", company="Електромонтажні роботи", url="https://x/101"),
            Vacancy(source="olx", id="102", title="Стропальник в Київ", company="АВ метал груп", url="https://x/102"),
            Vacancy(source="workua", id="103", title="Фармацевт", company="Аптека АНЦ", url="https://x/103"),
            Vacancy(source="olx", id="104", title="Вантажник з бронюванням", company="НОВА ПОШТА", description="Бронювання військовозобов'язаних, потрібен військово-обліковий документ", url="https://x/104"),
            Vacancy(source="workua", id="105", title="Інспектор з військового обліку", company="ПриватБанк", url="https://x/105"),
            Vacancy(source="olx", id="106", title="Бригадир на будівництво", description="Робота в дружній бригаді будівельників, є бомбосховище", url="https://x/106"),
            Vacancy(source="rabota", id="107", title="Операційна сестра", company="Оливия, медицинская клиника", url="https://x/107"),
            Vacancy(source="olx", id="108", title="Продавець-консультант, викладка на полках", company="Аврора", url="https://x/108"),
        ]
        for vac in civilian_cases:
            self.assertFalse(is_military_vacancy(vac), f"False positive on civilian: {vac.title} | {vac.company}")
            self.assertTrue(allowed(vac, s_on), f"Should allow civilian: {vac.title}")

    def test_no_medical_filter_blocks_medical_and_keeps_civilian(self) -> None:
        s_on = Settings(keywords=[], exclude=[], cities=[], no_medical=True)
        s_off = Settings(keywords=[], exclude=[], cities=[], no_medical=False)

        medical_cases = [
            Vacancy(source="workua", id="m1", title="Фармацевт", company="Аптека АНЦ", url="https://x/m1"),
            Vacancy(source="rabota", id="m2", title="Асистент стоматолога, медична сестра", company="Nikolov Dental Clinic", url="https://x/m2"),
            Vacancy(source="rabota", id="m3", title="Завідувач аптеки", company="Аптека АНЦ", url="https://x/m3"),
            Vacancy(source="rabota", id="m4", title="Медичний представник ОТС", company="КРКА Україна", url="https://x/m4"),
            Vacancy(source="workua", id="m5", title="Операційна сестра", company="Оливия, медицинская клиника", url="https://x/m5"),
            Vacancy(source="rabota", id="m6", title="Медичний реєстратор", company="ОН Клінік", url="https://x/m6"),
            Vacancy(source="rabota", id="m7", title="Фахівець з медичної підтримки", company="ДТЕК", url="https://x/m7"),
            Vacancy(source="olx", id="m8", title="Ветеринарний лікар / фельдшер", url="https://x/m8"),
            Vacancy(source="workua", id="m9", title="Лаборант", company="Сінево Україна", description="Медична лабораторія", url="https://x/m9"),
            Vacancy(source="rabota", id="m10", title="Спеціаліст в кабінет", description="Вимоги: середня спеціальна медична освіта, забір венозної крові", url="https://x/m10"),
        ]
        for vac in medical_cases:
            self.assertTrue(is_medical_vacancy(vac), f"Should detect medical: {vac.title} | {vac.company}")
            self.assertFalse(allowed(vac, s_on), f"Should block medical: {vac.title}")
            self.assertTrue(allowed(vac, s_off), f"Should allow when no_medical=False: {vac.title}")

        non_medical_cases = [
            Vacancy(source="olx", id="c1", title="Продавець-консультант (р-н 9 лікарні; правий берег)", url="https://x/c1"),
            Vacancy(source="rabota", id="c2", title="Комірник, комплектувальник", company="Оптіма-фарм, ЛТД", description="Провідний дистриб'ютор медичних препаратів", url="https://x/c2"),
            Vacancy(source="rabota", id="c3", title="Вантажник", company="Нова пошта", description="Офіційне працевлаштування, медичне страхування, медогляд", url="https://x/c3"),
            Vacancy(source="workua", id="c4", title="Повар в кафе", description="Наявність медичної книжки обов'язкова", url="https://x/c4"),
            Vacancy(source="rabota", id="c5", title="Інспектор з військового обліку", company="Starlight Media", description="Найбільша медіагрупа", url="https://x/c5"),
            Vacancy(source="workua", id="c6", title="Комірник в офіс", company="Zemits Ukraine", description="Виробник косметологічного обладнання для клінік", url="https://x/c6"),
            Vacancy(source="workua", id="c7", title="Охоронець в клініку", company="Приватна клініка", description="Охорона приміщення", url="https://x/c7"),
        ]
        for vac in non_medical_cases:
            self.assertFalse(is_medical_vacancy(vac), f"False positive on non-medical: {vac.title} | {vac.company}")
            self.assertTrue(allowed(vac, s_on), f"Should allow non-medical: {vac.title}")
