"""Фильтрация вакансий, канонизация городов, RU/UK синонимы и парсинг зарплат."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, AbstractSet

from app.config import fix_cyrillic_homoglyphs
from app.core.models import normalize_company

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings
    from app.core.models import Vacancy

# ── города: приводим uk/ru/en-написания и частые падежи к единой форме ───
CITY_ALIASES: dict[str, str] = {
    "киев": "киев", "київ": "киев", "kyiv": "киев", "kiev": "киев", "києві": "киев", "киеве": "киев",
    "харьков": "харьков", "харків": "харьков", "kharkiv": "харьков", "kharkov": "харьков", "харкові": "харьков",
    "одесса": "одесса", "одеса": "одесса", "odesa": "одесса", "odessa": "одесса", "одесі": "одесса",
    "днепр": "днепр", "дніпро": "днепр", "dnipro": "днепр", "дніпрі": "днепр", "днепропетровск": "днепр",
    "львов": "львов", "львів": "львов", "lviv": "львов", "lvov": "львов", "львові": "львов",
    "винница": "винница", "вінниця": "винница", "vinnytsia": "винница", "вінниці": "винница",
    "запорожье": "запорожье", "запоріжжя": "запорожье", "zaporizhzhia": "запорожье", "zaporozhe": "запорожье", "запоріжжі": "запорожье",
    "полтава": "полтава", "poltava": "полтава", "полтаві": "полтава",
    "николаев": "николаев", "миколаїв": "николаев", "mykolaiv": "николаев", "nikolaev": "николаев", "миколаєві": "николаев",
    "чернигов": "чернигов", "чернігів": "чернигов", "chernihiv": "чернигов", "chernigov": "чернигов", "чернігові": "чернигов",
    "черкассы": "черкассы", "черкаси": "черкассы", "cherkasy": "черкассы", "cherkassy": "черкассы", "черкасах": "черкассы",
    "ивано-франковск": "ивано-франковск", "івано-франківськ": "ивано-франковск", "ivano-frankivsk": "ивано-франковск",
    "ивано франковск": "ивано-франковск", "івано франківськ": "ивано-франковск", "івано-франківську": "ивано-франковск",
    "тернополь": "тернополь", "тернопіль": "тернополь", "ternopil": "тернополь", "ternopol": "тернополь", "тернополі": "тернополь",
    "ужгород": "ужгород", "uzhhorod": "ужгород", "uzhgorod": "ужгород", "ужгороді": "ужгород",
    "хмельницкий": "хмельницкий", "хмельницький": "хмельницкий", "khmelnytskyi": "хмельницкий", "khmelnitskiy": "хмельницкий", "хмельницькому": "хмельницкий",
    "кропивницкий": "кропивницкий", "кропивницький": "кропивницкий", "kropyvnytskyi": "кропивницкий", "kropivnitskiy": "кропивницкий", "кропивницькому": "кропивницкий",
    "сумы": "сумы", "суми": "сумы", "sumy": "сумы", "сумах": "сумы",
    "житомир": "житомир", "zhytomyr": "житомир", "zhitomir": "житомир", "житомирі": "житомир",
    "ровно": "ровно", "рівне": "ровно", "rivne": "ровно", "rovno": "ровно", "рівному": "ровно",
    "луцк": "луцк", "луцьк": "луцк", "lutsk": "луцк", "луцьку": "луцк",
    "черновцы": "черновцы", "чернівці": "черновцы", "chernivtsi": "черновцы", "chernovtsy": "черновцы", "чернівцях": "черновцы",
    "херсон": "херсон", "kherson": "херсон", "херсоні": "херсон",
    "кривой рог": "кривой рог", "кривий ріг": "кривой рог", "kryvyi rih": "кривой рог", "krivoy rog": "кривой рог", "кривому розі": "кривой рог",
    "белая церковь": "белая церковь", "біла церква": "белая церковь", "bila tserkva": "белая церковь", "білій церкві": "белая церковь",
    "бровары": "бровары", "бровари": "бровары", "brovary": "бровары", "броварах": "бровары",
    "ирпень": "ирпень", "ірпінь": "ирпень", "irpin": "ирпень", "ірпені": "ирпень",
    "буча": "буча", "bucha": "буча", "бучі": "буча",
    "каменское": "каменское", "кам'янське": "каменское", "кам’янське": "каменское", "kamianske": "каменское", "днепродзержинск": "каменское", "дніпродзержинськ": "каменское",
    "кременчуг": "кременчуг", "кременчук": "кременчуг", "kremenchuk": "кременчуг", "kremenchug": "кременчуг",
    "мукачево": "мукачево", "мукачеве": "мукачево", "mukachevo": "мукачево",
    "подольск": "подольск", "подільськ": "подольск", "podilsk": "подольск", "котовск": "подольск", "котовськ": "подольск",
    "борисполь": "борисполь", "бориспіль": "борисполь", "boryspil": "борисполь", "borispol": "борисполь",
    "шептицкий": "шептицкий", "шептицький": "шептицкий", "sheptytskyi": "шептицкий", "sheptytsky": "шептицкий", "червоноград": "шептицкий",
    "вишневое": "вишневое", "вишневе": "вишневое", "vyshneve": "вишневое", "vishnevoe": "вишневое",
    "павлоград": "павлоград", "pavlohrad": "павлоград", "pavlograd": "павлоград",
    "краматорск": "краматорск", "краматорськ": "краматорск", "kramatorsk": "краматорск",
    "измаил": "измаил", "ізмаїл": "измаил", "izmail": "измаил", "izmayil": "измаил",
    "дрогобыч": "дрогобыч", "дрогобич": "дрогобыч", "drohobych": "дрогобыч", "drogobych": "дрогобыч",
    "каменец-подольский": "каменец-подольский", "кам'янець-подільський": "каменец-подольский", "кам’янець-подільський": "каменец-подольский", "kamianets-podilskyi": "каменец-подольский", "каменец подольский": "каменец-подольский", "кам'янець подільський": "каменец-подольский",
    "славянск": "славянск", "слов'янськ": "славянск", "слов’янськ": "славянск", "sloviansk": "славянск", "slavyansk": "славянск",
    "вышгород": "вышгород", "вишгород": "вышгород", "vyshhorod": "вышгород", "vyshgorod": "вышгород",
    "александрия": "александрия", "олександрія": "александрия", "oleksandriia": "александрия", "aleksandriya": "александрия",
    "никополь": "никополь", "нікополь": "никополь", "nikopol": "никополь",
    "умань": "умань", "uman": "умань",
    "конотоп": "конотоп", "konotop": "конотоп",
    "бердичев": "бердичев", "бердичів": "бердичев", "berdychiv": "бердичев", "berdichev": "бердичев",
    "ковель": "ковель", "kovel": "ковель",
    "коломыя": "коломыя", "коломия": "коломыя", "kolomyia": "коломыя", "kolomyya": "коломыя",
    "смела": "смела", "сміла": "смела", "smila": "смела", "smela": "смела",
    "нежин": "нежин", "ніжин": "нежин", "nizhyn": "нежин", "nezhin": "нежин",
    "прилуки": "прилуки", "pryluky": "прилуки", "priluki": "прилуки",
    "черноморск": "черноморск", "чорноморськ": "черноморск", "chornomorsk": "черноморск", "ильичевск": "черноморск", "іллічівськ": "черноморск",
    "стрый": "стрый", "стрий": "стрый", "stryi": "стрый", "stryy": "стрый",
    "калуш": "калуш", "kalush": "калуш",
    "фастов": "фастов", "фастів": "фастов", "fastiv": "фастов", "fastov": "фастов",
    "обухов": "обухов", "обухів": "обухов", "obukhiv": "обухов", "obukhov": "обухов",
    "трускавец": "трускавец", "трускавець": "трускавец", "truskavets": "трускавец",
    "коростень": "коростень", "korosten": "коростень",
    "шостка": "шостка", "shostka": "шостка",
    "лубны": "лубны", "лубни": "лубны", "lubny": "лубны",
    "миргород": "миргород", "myrhorod": "миргород", "mirgorod": "миргород",
    "самар": "самар", "samar": "самар", "новомосковск": "самар", "новомосковськ": "самар", "novomoskovsk": "самар",
    "первомайск": "первомайск", "первомайськ": "первомайск", "pervomaisk": "первомайск", "pervomaysk": "первомайск",
    "вознесенск": "вознесенск", "вознесенськ": "вознесенск", "voznesensk": "вознесенск",
    "белгород-днестровский": "белгород-днестровский", "білгород-дністровський": "белгород-днестровский", "bilhorod-dnistrovskyi": "белгород-днестровский", "белгород днестровский": "белгород-днестровский",
    "кировоград": "кропивницкий", "кіровоград": "кропивницкий",
}

REMOTE_TOKENS = ("удалён", "удален", "віддален", "видален", "remote", "дистанц")
ALL_TOKENS = ("вся укр", "все", "всі", "all", "украина", "україна", "любой", "будь-як")
FULL_TOKENS = ("полн", "повна", "повний", "повне", "full")
PART_TOKENS = ("частичн", "частков", "неполн", "неповн", "part", "підробіт", "подработ")
HYBRID_TOKENS = ("гибрид", "гібрид", "hybrid")

KEYWORD_SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("разработчик", "розробник"),
    ("программист", "програміст"),
    ("backend", "back-end", "бекенд", "бек-енд", "бэкенд", "бэк-энд"),
    ("frontend", "front-end", "фронтенд", "фронт-енд"),
    ("fullstack", "full-stack", "фулстек", "фуллстек", "фул-стек"),
    ("продажи", "продаж"),
    ("продавец", "продавець", "продавц", "продавч"),
    ("кассир", "касир"),
    ("повар", "кухар", "кухарь"),
    ("кладовщик", "комірник"),
    ("водитель", "водій"),
    ("грузчик", "вантажник"),
    ("уборщица", "уборщик", "прибиральниця", "прибиральник"),
    ("охранник", "охоронник", "охоронець"),
    ("швея", "швачка"),
    ("сварщик", "зварювальник", "зварник"),
    ("слесарь", "слюсар"),
    ("электрик", "електрик", "електромонтер", "электромонтер"),
    ("курьер", "кур'єр", "курʼєр"),
    ("дворник", "двірник"),
    ("разнорабочий", "різноробочий", "подсобник", "підсобник"),
    ("упаковщик", "пакувальник", "фасовщик", "фасувальник", "фасувальниця"),
    ("сметчик", "кошторисник"),
    ("токарь", "токар"),
    ("строитель", "будівельник"),
    ("парикмахер", "перукар"),
    ("сиделка", "доглядальниця"),
    ("медсестра", "медична сестра"),
    ("тестировщик", "тестувальник"),
    ("аналитик", "аналітик"),
    ("инженер", "інженер"),
    ("верстальщик", "верстальник"),
    ("преподаватель", "викладач"),
    ("учитель", "вчитель"),
    ("администратор", "адміністратор"),
    ("1с", "1c"),
)

_SYNONYM_MAP: dict[str, tuple[str, ...]] = {
    item: group for group in KEYWORD_SYNONYMS for item in group
}

SALARY_NUM_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[\s\u00a0\u2007\u202f]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(тис\.?|тыс\.?|k\b|к\b)?",
    re.IGNORECASE,
)

# Гражданские упоминания воинского учёта/бронирования не должны считаться военной вакансией
_CIVILIAN_MILITARY_NOISE_RE = re.compile(
    r"(?:"
    r"військово[\s-]*обліков\w*"
    r"|військов\w*\s+облік\w*"
    r"|військов\w*\s+квит\w*"
    r"|військовозобов['’]?язан\w*"
    r"|воинск\w*\s+уч[её]т\w*"
    r"|военн\w*\s+билет\w*"
    r"|военнообязан\w*"
    r"|переваг\w*\s+ветеран\w*"
    r")",
    re.IGNORECASE,
)

_WB_L = r"(?<![a-zа-яіїєґ0-9_])"
_WB_R = r"(?![a-zа-яіїєґ0-9_])"

_MILITARY_ABBRS = (
    "зсу", "всу", "тро", "дпсу", "нгу", "дшв", "ссо", "сбс", "вмс",
    "ппо", "пво", "реб", "рэб", "рхбз", "тцк", "гур", "цруа", "убас",
    "пбс", "бпс", "бпла", "бпак",
    "омбр", "ошбр", "одшбр", "оабр", "отбр", "обр", "обртро", "омпб",
    "ошб", "орб", "осб", "обсп", "осп", "озбр", "огшбр", "обмп", "обрмп",
    "опбпс", "опбс", "омп", "оаб", "орр",
    "бтр", "бмп", "ббм", "сау", "рсзв", "птрк", "пзрк", "зрк",
    "агс", "рпг", "спг", "кшм", "в/ч", "вч",
    "азов", "хартія", "хартия", "luftwaffe",
)

_MILITARY_RE = re.compile(
    rf"{_WB_L}(?:"
    + "|".join(re.escape(a) for a in _MILITARY_ABBRS)
    + r"|військов\w*|военн\w*"
    + r"|збройн\w*\s+сил\w*|вооружен\w*\s+сил\w*"
    + r"|сил[аи]?\s+(?:оборони|тероборони|територіальної\s+оборони|безпілотних\s+систем|спеціальних\s+операцій)"
    + r"|територіальн\w*\s+оборон\w*|территориальн\w*\s+оборон\w*"
    + r"|сухопутн\w*\s+(?:військ\w*|войск\w*)|повітрян\w*\s+сил\w*|десантно[\s-]*штурмов\w*"
    + r"|морськ\w*\s+піхот\w*|морск\w*\s+пехот\w*"
    + r"|національн\w*\s+гвард\w*|национальн\w*\s+гвард\w*|нацгвард\w*"
    + r"|прикордонн\w*\s+служб\w*|пограничн\w*\s+служб\w*|держприкордон\w*"
    + r"|центр\w*\s+рекрутинг\w*|рекрутингов\w*\s+центр\w*"
    + r"|українськ\w*\s+армі\w*|украинск\w*\s+арми\w*"
    + r"|служб\w*\s+(?:за|по)\s+контракт\w*|служб\w*\s+(?:в|у|до)\s+армі\w*|служб\w*\s+(?:за|по)\s+мобілізац\w*"
    + r"|птахи\s+мадяра|вовк[иі]\s+да\s+вінчі|волк[иі]\s+да\s+винчи|drone\s+force"
    + r"|(?:в/ч|вч|частин[аиуі]|часть)\s*[аaтt]?\d{3,4}"
    + r"|\d{1,3}\s*(?:-[а-яіїєґ]{1,3})?\s*(?:окрем\w*\s+)?(?:бригад\w*|батальйон\w*|батальон\w*|полк\w*|дивізіон\w*|дивизион\w*|корпус\w*|оп)"
    + r"|(?:окрем\w*|штурмов\w*|механізован\w*|механизирован\w*|артилер\w*|артиллер\w*|танков\w*|десантн\w*|піхотн\w*|пехотн\w*|ракетн\w*|зенітн\w*|зенитн\w*|гвардійськ\w*|стрілецьк\w*|стрелков\w*)\s+(?:бригад\w*|полк\w*)"
    + r"|полк\w*\s+(?:безпілотн\w*|бпс|бпла|реб|зв['’]язку|спецпризначен\w*|охорони|зсу|нгу|\d+)"
    + r"|батальйон\w*|батальон\w*|взвод\w*|дивізіон\w*|дивизион\w*"
    + r"|(?:стрілецьк\w*|штурмов\w*|танков\w*|піхотн\w*|розвідувальн\w*|ремонтн\w*|ударн\w*|снайпер\w*|безпілотн\w*|мінометн\w*|гранатометн\w*|кулеметн\w*|саперн\w*|командир\w*|технік\w*|медик\w*|сержант\w*|старшин\w*|діловод\w*|офіцер\w*)\s+рот[аиуі]"
    + r"|рот[аиуі]\s+(?:бпс|бпла|охорони|вогневої|снайпер\w*|безпілотн\w*|ударн\w*|розвідки|\d+)"
    + r"|бойов\w*\s+медик\w*|боев\w*\s+медик\w*|санітарн\w*\s+інструктор\w*|санитарн\w*\s+инструктор\w*"
    + r"|стрілець|стрільц\w*|стрелок|стрелк\w*|кулеметник\w*|пулеметчик\w*|гранатометник\w*|гранатометчик\w*"
    + r"|міномет\w*|миномет\w*|артилерист\w*|артиллерист\w*|зенітник\w*|зенитчик\w*"
    + r"|сапер\w*|снайпер\w*|штурмовик\w*|піхотин\w*|пехотин\w*|десантник\w*|танкіст\w*|танкист\w*"
    + r"|розвідник\w*|разведчик\w*|навідник\w*|наводчик\w*|номер\s+обслуги"
    + r"|(?:пілот\w*|пилот\w*|оператор\w*)\s+(?:бпла|бпак|бпс|fpv|дрон\w*|реб|рлс|птрк|пзрк)"
    + r"|штаб\w*\s+(?:батальйон\w*|батальон\w*|бригад\w*|полк\w*|дивізіон\w*)"
    + r"|начальник\s+(?:штаб\w*|групи\s+розвідки|групи\s+зв['’]язку|групи\s+персоналу)"
    + r"|командир\w*\s+(?:танк\w*|відділен\w*|отделен\w*|гармат\w*|оруд\w*|екіпаж\w*|экипаж\w*|розрахунк\w*|расчет\w*|бойов\w*|боев\w*|взвод\w*|роти|роты|батальйон\w*|батальон\w*)"
    + r"|відділен\w*\s+протид\w*\s+технічн\w*\s+засоб\w*\s+розвідк\w*"
    + r"|груп[аи]\s+(?:секретн\w*\s+документальн\w*|криптографічн\w*\s+захист\w*)"
    + rf"){_WB_R}",
    re.IGNORECASE,
)


def is_military_vacancy(vac: "Vacancy") -> bool:
    """Определяет военные вакансии (ЗСУ, ТрО, НГУ, ДПСУ, в/ч, центры рекрутинга и боевые должности)."""
    raw = norm_text(f"{vac.title} {vac.company} {vac.description} {vac.employment}")
    if not raw:
        return False
    cleaned = _CIVILIAN_MILITARY_NOISE_RE.sub(" ", raw)
    return bool(_MILITARY_RE.search(cleaned))


_CIVILIAN_MEDICAL_NOISE_RE = re.compile(
    r"(?:"
    r"медичн\w*\s+(?:книжк\w*|страхуван\w*|огляд\w*|комісі\w*|довідк\w*)"
    r"|медицинск\w*\s+(?:книжк\w*|страхован\w*|осмотр\w*|комисси\w*|справк\w*)"
    r"|санітарн\w*\s+книжк\w*|санитарн\w*\s+книжк\w*"
    r"|медкнижк\w*|медстрах\w*|медогляд\w*|медосмотр\w*|медкомісі\w*|медкомисси\w*"
    r")",
    re.IGNORECASE,
)

_MEDICAL_TITLE_RE = re.compile(
    rf"{_WB_L}(?:"
    r"лікар(?!н)\w*|врач\w*"
    r"|медик\w*|парамедик\w*|медпрацівник\w*|медработник\w*|медперсонал\w*"
    r"|медсестр\w*|медбрат\w*"
    r"|медичн\w*\s+(?:сестр\w*|брат\w*|працівник\w*|персонал\w*|представник\w*|реєстратор\w*|директор\w*|координатор\w*|асистент\w*|консультант\w*|статистик\w*|експерт\w*|радник\w*|куратор\w*|підтримк\w*)"
    r"|медицинск\w*\s+(?:сестр\w*|брат\w*|работник\w*|персонал\w*|представител\w*|регистратор\w*|директор\w*|координатор\w*|ассистент\w*|консультант\w*|статистик\w*|эксперт\w*|поддержк\w*)"
    r"|(?:операційн\w*|операционн\w*|палатн\w*|постов\w*|процедурн\w*|маніпуляційн\w*|манипуляционн\w*|старш\w*|головн\w*|главн\w*|дільничн\w*|участков\w*|патронажн\w*)\s+(?:(?:медичн\w*|медицинск\w*)\s+)?сестр\w*"
    r"|фахівець\s+з\s+медичн\w*|специалист\s+по\s+медицинск\w*"
    r"|фельдшер\w*|акушер\w*|санітар(?:к\w*|а|у|ом|и|ів|ов)?"
    r"|стоматолог\w*|ортодонт\w*|імплантолог\w*|имплантолог\w*|ендодонтист\w*|эндодонтист\w*|пародонтолог\w*"
    r"|зубн\w*\s+(?:технік\w*|техник\w*)|(?:стоматологічн\w*|зубн\w*)\s+гігієніст\w*|гігієніст\w*\s+зубн\w*"
    r"|(?:асистент\w*|ассистент\w*|помічник\w*|помощник\w*)\s+(?:стоматолог\w*|лікар(?!н)\w*|врач\w*|фармацевт\w*|провізор\w*|провизор\w*|ветеринар\w*)"
    r"|хірург\w*|хирург\w*|нейрохірург\w*|нейрохирург\w*|кардіохірург\w*|кардиохирург\w*"
    r"|терапевт\w*|педіатр\w*|педиатр\w*|неонатолог\w*|гінеколог\w*|гинеколог\w*"
    r"|невролог\w*|невропатолог\w*|кардіолог\w*|кардиолог\w*|офтальмолог\w*|окуліст\w*|окулист\w*|оптометрист\w*"
    r"|дерматолог\w*|дерматовенеролог\w*|трихолог\w*|подолог\w*|уролог\w*|андролог\w*|проктолог\w*"
    r"|онколог\w*|мамолог\w*|маммолог\w*|гастроентеролог\w*|гастроэнтеролог\w*|гепатолог\w*"
    r"|ендокринолог\w*|эндокринолог\w*|отоларинголог\w*|оториноларинголог\w*|лор"
    r"|анестезіолог\w*|анестезиолог\w*|реаніматолог\w*|реаниматолог\w*|травматолог\w*|ортопед\w*"
    r"|рентгенолог\w*|радіолог\w*|радиолог\w*|узд|узи|сонолог\w*|ендоскопіст\w*|эндоскопист\w*"
    r"|психіатр\w*|психиатр\w*|психотерапевт\w*|нарколог\w*|інфекціоніст\w*|инфекционист\w*"
    r"|гематолог\w*|пульмонолог\w*|нефролог\w*|ревматолог\w*|алерголог\w*|аллерголог\w*|імунолог\w*|иммунолог\w*"
    r"|венеролог\w*|патологоанатом\w*|судмедексперт\w*|судмедэксперт\w*|епідеміолог\w*|эпидемиолог\w*"
    r"|токсиколог\w*|фтизіатр\w*|фтизиатр\w*|комбустіолог\w*|репродуктолог\w*|ембріолог\w*|эмбриолог\w*"
    r"|флеболог\w*|вертебролог\w*|остеопат\w*|фізіотерапевт\w*|физиотерапевт\w*|реабілітолог\w*|реабилитолог\w*"
    r"|фізичн\w*\s+терапевт\w*|ерготерапевт\w*|эрготерапевт\w*|кінезіотерапевт\w*|кинезиотерапевт\w*|дієтолог\w*|диетолог\w*"
    r"|фармацевт\w*|провізор\w*|провизор\w*|аптекар\w*|медпредставник\w*|медпредставител\w*"
    r"|фармпредставник\w*|фармпредставител\w*|фармаконагляд\w*|фармаконадзор\w*"
    r"|(?:завідувач\w*|завідуюч\w*|заведующ\w*|керівник\w*|директор\w*)\s+аптек\w*"
    r"|ветеринар\w*|ветлікар\w*|ветврач\w*|ветфельдшер\w*"
    r"|рентген[\s-]*лаборант\w*|медлаборант\w*|клінічн\w*\s+лаборант\w*|клиническ\w*\s+лаборант\w*"
    r"|фельдшер[\s-]*лаборант\w*|біолог[\s-]*лаборант\w*"
    r"|інтерн[\s-]*(?:лікар\w*|стоматолог\w*|фармацевт\w*|провізор\w*)"
    + rf"){_WB_R}",
    re.IGNORECASE,
)

_MEDICAL_LAB_CONTEXT_RE = re.compile(
    rf"{_WB_L}(?:медичн\w*\s+лаборатор\w*|медицинск\w*\s+лаборатор\w*|клініко[\s-]*діагностичн\w*"
    r"|сінево|synevo|діла|dila|інвітро|invitro|ескулаб|смартлаб|клінік\w*|клиник\w*|лікарн\w*|больниц\w*)"
    + rf"{_WB_R}",
    re.IGNORECASE,
)

_MEDICAL_EDU_RE = re.compile(
    rf"{_WB_L}(?:"
    r"(?:медичн\w*|медицинск\w*|фармацевтичн\w*|фармацевтическ\w*|ветеринарн\w*)\s+(?:освіт\w*|образован\w*)"
    r"|диплом\w*\s+(?:лікар(?!н)\w*|врач\w*|медсестр\w*|фармацевт\w*|провізор\w*|провизор\w*|фельдшер\w*|стоматолог\w*|ветеринар\w*)"
    r"|сертифікат\w*\s+лікар(?!н)\w*|сертификат\w*\s+врач\w*"
    r"|(?:лікарськ\w*|врачебн\w*)\s+(?:категорі\w*|категори\w*|практик\w*|стаж\w*)"
    r"|забір\s+(?:крові|венозн\w*|біоматеріал\w*|аналіз\w*)|забор\s+(?:крови|венозн\w*|биоматериал\w*|анализ\w*)"
    r"|внутрішньовенн\w*\s+(?:ін['’]?єкц\w*|маніпуляц\w*)|внутривенн\w*\s+(?:инъекц\w*|манипуляц\w*)"
    + rf"){_WB_R}",
    re.IGNORECASE,
)


def is_medical_vacancy(vac: "Vacancy") -> bool:
    """Определяет медицинские, фармацевтические и ветеринарные вакансии без ложных срабатываний на медкнижку/страховку/адрес."""
    title = norm_text(vac.title)
    if title and _MEDICAL_TITLE_RE.search(title):
        return True
    ctx = norm_text(f"{vac.company} {vac.description}")
    if title and re.search(rf"{_WB_L}лаборант\w*{_WB_R}", title) and _MEDICAL_LAB_CONTEXT_RE.search(ctx):
        return True
    desc = norm_text(vac.description)
    if desc:
        cleaned = _CIVILIAN_MEDICAL_NOISE_RE.sub(" ", desc)
        if _MEDICAL_EDU_RE.search(cleaned):
            return True
    return False


def norm_text(text: str) -> str:
    s = fix_cyrillic_homoglyphs(text or "").casefold().replace("ё", "е")
    s = re.sub(r"[\u2010\u2011\u2012\u2013\u2014\u2212]", "-", s)
    return re.sub(r"\s+", " ", s).strip()


def expand_token(token: str) -> tuple[str, ...]:
    norm = norm_text(token)
    if not norm:
        return ()
    variants: list[str] = [norm]
    if norm in _SYNONYM_MAP:
        variants.extend(_SYNONYM_MAP[norm])
    if "-" in norm:
        variants.append(norm.replace("-", ""))
        variants.append(norm.replace("-", " "))
    return tuple(dict.fromkeys(v for v in variants if v))


def token_in_text(token: str, hay: str) -> bool:
    for variant in expand_token(token):
        escaped = re.escape(variant)
        if len(variant) <= 3:
            left = r"(?<![a-zа-яіїєґ0-9_])" if variant[0].isalnum() else ""
            right = r"(?![a-zа-яіїєґ0-9_+#])" if variant[-1].isalnum() else r"(?![a-zа-яіїєґ0-9_])"
            if re.search(f"{left}{escaped}{right}", hay):
                return True
            continue
        if variant == "java":
            if re.search(r"(?<![a-z0-9_])java(?!script)(?![a-z0-9_])", hay):
                return True
            continue
        if variant.isascii() and variant[0].isalnum():
            if re.search(rf"(?<![a-z0-9_]){escaped}", hay):
                return True
            continue
        if variant in hay:
            return True
    return False


def split_cities(settings: "Settings") -> tuple[list[str], bool, bool]:
    names: list[str] = []
    want_remote = False
    want_all = False
    for city in settings.cities:
        low = norm_text(city)
        if not low:
            continue
        if any(tok in low for tok in REMOTE_TOKENS):
            want_remote = True
        elif any(tok in low for tok in ALL_TOKENS):
            want_all = True
        else:
            names.append(low)
    return names, want_remote, want_all


def register_city_alias(alias: str, canonical: str) -> None:
    """Динамически регистрирует RU/UK/EN-синоним города (для малых городов из справочников сайтов)."""
    a = norm_text(alias)
    c = norm_text(canonical)
    if a and c and a not in CITY_ALIASES:
        CITY_ALIASES[a] = CITY_ALIASES.get(c, c)


_TRANSLIT_RU = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "e",
    "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "i", "й": "y", "к": "k", "л": "l",
    "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ы": "y",
    "ю": "yu", "я": "ya", "ь": "", "ъ": "", "'": "", "’": "",
}
_TRANSLIT_UK = {
    **_TRANSLIT_RU,
    "г": "h", "и": "y", "ї": "yi", "є": "ye", "й": "i",
}


def city_slug_candidates(name: str) -> list[str]:
    """Генерирует вероятные латинские слаги города (RU и UK транслитерация)."""
    raw = norm_text(name)
    if not raw:
        return []
    out: list[str] = []
    if re.fullmatch(r"[a-z0-9\s-]+", raw):
        out.append(re.sub(r"\s+", "-", raw).strip("-"))
        out.append(re.sub(r"[\s-]+", "", raw))
    for table in (_TRANSLIT_RU, _TRANSLIT_UK):
        mapped = "".join(table.get(ch, ch if ch.isascii() and (ch.isalnum() or ch in " -") else "") for ch in raw)
        dashed = re.sub(r"[\s-]+", "-", mapped).strip("-")
        joined = dashed.replace("-", "")
        for cand in (dashed, joined):
            if cand and cand not in out:
                out.append(cand)
    return out


def canon_city(word: str) -> str:
    norm = norm_text(word).replace("’", "'")
    if norm in CITY_ALIASES:
        return CITY_ALIASES[norm]
    spaced = norm.replace("-", " ")
    if spaced in CITY_ALIASES:
        return CITY_ALIASES[spaced]
    return norm


def city_ok(vac_city: str, wanted: list[str], want_all: bool = False) -> bool:
    if not wanted:
        return True
    if not vac_city:
        return want_all
    low = norm_text(vac_city)
    if "вся укр" in low or "уся укр" in low:
        return want_all

    segments = [seg.strip() for seg in re.split(r"[,;·/|()]+", low) if seg.strip()]
    canon_segments = {canon_city(seg) for seg in segments}
    words = {w for w in re.split(r"[\s,;:.·/|()]+", low) if w}
    canon_words = {canon_city(w) for w in words}

    for target in wanted:
        target_canon = canon_city(target)
        if target_canon in canon_segments or target_canon in canon_words:
            return True
        parts = {p for p in target_canon.replace("-", " ").split() if p}
        if len(parts) > 1 and parts.issubset(canon_words):
            return True
        if len(target_canon) >= 4 and len(parts) == 1:
            stem = target_canon[:-1] if len(target_canon) >= 5 else target_canon
            if any(seg.startswith(stem) for seg in canon_segments):
                return True
    return False


def _segment_rate(seg: str, settings: "Settings") -> float:
    has_uah = any(t in seg for t in ("грн", "uah"))
    has_usd = any(t in seg for t in ("usd", "$", "дол"))
    has_eur = any(t in seg for t in ("eur", "€", "євро", "евро"))
    if has_uah and not (has_usd or has_eur):
        return 1.0
    if has_usd and not has_uah:
        return settings.usd_rate
    if has_eur and not has_uah:
        return settings.eur_rate
    return 1.0


def salary_uah(vac_salary: str, settings: "Settings") -> float | None:
    text = norm_text(vac_salary)
    if not text:
        return None

    # Разбиваем на сегменты по скобкам/слешам, чтобы в строках вида
    # '180 000 – 225 000 грн (4000 - 5000 USD)' гривны не умножались на курс доллара.
    segments = [s.strip() for s in re.split(r"[()\[\]/|]+", text) if s.strip()]
    fallback_rate = _segment_rate(text, settings)

    amounts: list[float] = []
    for seg in segments:
        has_any_cur = any(t in seg for t in ("грн", "uah", "usd", "$", "дол", "eur", "€", "євро", "евро"))
        rate = _segment_rate(seg, settings) if has_any_cur else fallback_rate
        for match in SALARY_NUM_RE.finditer(seg):
            int_part = re.sub(r"\D", "", match.group(1) or "")
            if not int_part:
                continue
            frac_part = match.group(2)
            suffix = (match.group(3) or "").casefold()
            val = float(f"{int_part}.{frac_part}") if frac_part else float(int_part)
            if val <= 0:
                continue
            if suffix:
                val *= 1000.0
            amounts.append(val * rate)

    return max(amounts) if amounts else None


def salary_ok(vac_salary: str, settings: "Settings") -> bool:
    if settings.salary_min <= 0:
        return True
    value = salary_uah(vac_salary, settings)
    if value is None:
        return not settings.strict_salary
    return value >= settings.salary_min


def allowed(
    vac: "Vacancy",
    settings: "Settings",
    blocked_companies: AbstractSet[str] | None = None,
) -> bool:
    if blocked_companies and vac.company:
        if normalize_company(vac.company) in blocked_companies:
            return False

    if settings.no_military and is_military_vacancy(vac):
        return False

    if settings.no_medical and is_medical_vacancy(vac):
        return False

    hay = norm_text(f"{vac.title} {vac.company} {vac.description} {vac.employment}")

    keywords = [k for k in settings.keywords if k.strip()]
    if keywords:
        ok = (
            all(token_in_text(k, hay) for k in keywords)
            if settings.require_all_keywords
            else any(token_in_text(k, hay) for k in keywords)
        )
        if not ok:
            return False

    for token in settings.exclude:
        if token.strip() and token_in_text(token, hay):
            return False

    city_names, want_remote, want_all = split_cities(settings)
    city_hit = city_ok(vac.city, city_names, want_all)
    remote_hit = vac.remote or any(tok in norm_text(f"{vac.city} {hay}") for tok in REMOTE_TOKENS)
    if city_names or want_remote:
        if not (city_hit or (want_remote and remote_hit)):
            return False

    if not salary_ok(vac.salary, settings):
        return False

    if settings.employment and not _employment_ok(vac, settings):
        return False

    return True


def _employment_ok(vac: "Vacancy", settings: "Settings") -> bool:
    modes = {norm_text(m) for m in settings.employment if m.strip()}
    txt = norm_text(f"{vac.employment} {vac.title} {vac.description} {vac.city}")

    if any(m in modes for m in ("полная", "повна", "full")) and any(t in txt for t in FULL_TOKENS):
        return True
    if any(m in modes for m in ("частичная", "часткова", "неполная", "неповна", "part")) and any(t in txt for t in PART_TOKENS):
        return True
    if any(m in modes for m in ("удаленка", "удаленно", "віддалено", "віддалена", "дистанционно", "дистанційно", "remote")):
        if vac.remote or any(t in txt for t in REMOTE_TOKENS):
            return True
    if any(m in modes for m in ("гибрид", "гібрид", "hybrid")) and any(t in txt for t in HYBRID_TOKENS):
        return True

    markers = FULL_TOKENS + PART_TOKENS + REMOTE_TOKENS + HYBRID_TOKENS + ("зайнят", "занят", "график", "графік")
    return not any(t in txt for t in markers)
