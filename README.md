# Vacancy Radar — мониторинг вакансий Украины (Telegram Bot + Mini App + Web)

Асинхронный сервис собирает свежие вакансии с **Work.ua**, **robota.ua** и **OLX.ua (раздел «Робота»)**, убирает дубли и рекламный спам и доставляет релевантные карточки в Telegram и веб-дашборд.

### Основные возможности
- **3 площадки в одном окне:** Work.ua, robota.ua (GraphQL + REST fallback), OLX Робота (без ротации платных TOP-объявлений).
- **Все города Украины:** 60+ встроенных городов с RU/UK/EN-синонимами + динамическая подгрузка справочников малых городов (Work.ua 1500+, robota.ua 3700+, OLX) + автоисправление опечаток раскладки (`Cумы` → `Сумы`).
- **Умная фильтрация:** RU/UK синонимы профессий, фильтры «Без военных вакансий» (`no_military`) и «Без медицинских вакансий» (`no_medical`), «Без опыта», «Без резюме», «Студентам», «Людям с инвалидностью», «С бронью», «Без агентств», «С телефоном», минимальная зарплата с конвертацией $/€, тихие часы и чёрный список компаний.
- **Сквозная система аккаунтов (Bot + Telegram Mini App + Web):**
  - Внутри **Telegram Mini App** — автоматический вход в 0 кликов по криптографической подписи `initData`.
  - В обычном браузере — кнопка **«✈️ Войти через Telegram»** (подтверждение в 1 тап в боте + 30-дневная `HttpOnly`-сессия) и резервный **логин/пароль** (PBKDF2-HMAC-SHA256).
  - Доступ для новых пользователей — по **инвайт-кодам/ссылкам** или с **одобрения администратора** кнопками `✅ Одобрить / ❌ Отклонить` в Telegram.
  - У каждого аккаунта свои фильтры, города, избранное, скрытые, CRM-воронка, заметки, ЧС и личные уведомления; одинаковые запросы к сайтам-донорам объединяются в общем пуле.
- **Поиск по собранной базе** прямо в Telegram (`🔍 Поиск по базе`) и в Web UI, экспорт в CSV, live-обновления через SSE.
- **Автоматический HTTPS-туннель** (`cloudflared`) для работы Telegram Mini App с обычного ПК без VPS.

---

### Структура проекта

```text
vacancy-radar/
├── app/
│   ├── config.py             # настройки (Settings), валидация, нормализация опечаток, логирование
│   ├── core/
│   │   ├── models.py         # Vacancy, SourceHealth, CycleReport, URL-санитайзинг
│   │   ├── filters.py        # RU/UK синонимы, города, анти-военный и анти-мед фильтры, ЗП
│   │   ├── analytics.py      # аналитика рынка: медиана, P25–P75, гистограмма, сферы и топы
│   │   ├── security.py       # PBKDF2-HMAC-SHA256 хэши паролей, сессионные токены, инвайт-коды
│   │   ├── http.py           # httpx + per-host pacing + curl_cffi TLS fallback
│   │   └── engine.py         # мультипользовательский MonitoringEngine + EventBus (SSE)
│   ├── parsers/
│   │   ├── base.py           # базовый контракт парсеров
│   │   ├── workua.py         # Work.ua (HTML, слаговые и ?region=ID URL, динамический справочник)
│   │   ├── rabota.py         # robota.ua (GraphQL BY_DATE + REST fallback + словарь городов)
│   │   └── olx.py            # OLX Робота (анти-TOP фильтр, перевод UTC → локальное время)
│   ├── storage/
│   │   ├── db.py             # SQLite / aiosqlite (WAL, FK cascade, авто-миграции)
│   │   └── repository.py     # аккаунты, сессии, инвайты, вакансии, CRM, ЧС, поиск по базе
│   ├── bot/
│   │   ├── notifier.py       # HTML-карточки вакансий и утренние дайджесты
│   │   ├── views.py          # интерактивное меню, поиск по базе и админка в Telegram
│   │   ├── callbacks.py      # обработчики кнопок, визарды ввода, 1-тап подтверждение входа
│   │   ├── commands.py       # /start (в т.ч. login_ и inv_ диплинки) и слэш-команды
│   │   └── runner.py         # жизненный цикл бота и синхронизация кнопки Mini App
│   └── web/
│       ├── auth.py           # проверка подписи Telegram WebApp initData и локального трафика
│       ├── tunnel.py         # автозапуск Cloudflare Quick Tunnel для Mini App
│       ├── server.py         # aiohttp API, авторизация, админка, SSE, экспорт CSV
│       └── static/           # SPA-интерфейс (index.html, styles.css, app.js)
├── main.py                   # точка входа: Telegram-бот + Mini App + Web-дашборд
├── web_server.py             # автономный Web-дашборд без Telegram
├── smoke.py                  # CLI-диагностика парсеров
├── start.bat / start_bg.bat / stop.bat / start_web.bat # запуск на Windows (консоль или тихий фон)
├── tests/                    # автотесты (26 тестов: фильтры, парсеры, БД, движок, аналитика, Web, Bot)
├── requirements.txt / .env.example
└── Dockerfile / docker-compose.yml / vacancy_bot.service
```

---

## 1. Быстрый старт (Windows)

```bat
git clone https://github.com/St1rben/vacancy-radar.git
cd vacancy-radar

python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

copy .env.example .env
```

Откройте `.env` и заполните минимум:
- `BOT_TOKEN` — получите у [@BotFather](https://t.me/BotFather) (`/newbot`).
- `CHAT_ID` — ваш Telegram ID (у [@userinfobot](https://t.me/userinfobot)). Если оставить пустым, администратором станет первый аккаунт, нажавший `/start`.

Запуск:
```bat
start.bat        :: Telegram-бот + Web-дашборд (http://127.0.0.1:8080) + Mini App
start_bg.bat     :: тихий запуск в фоне без окна консоли (pythonw.exe)
stop.bat         :: остановить фоновый процесс Vacancy Radar
start_web.bat    :: только Web-дашборд без Telegram
```

> При первом запуске база данных `data/vacancies.db` создаётся автоматически (в репозитории её нет). Уже существующие на сайтах вакансии тихо сохраняются как «виденные», чтобы не заспамить чат.

Для автоматической работы **Telegram Mini App** с ПК без VPS установите `cloudflared` (или укажите `MINIAPP_TUNNEL=off` в `.env`, если Mini App не нужен).

---

## 2. Запуск на Linux / VPS (systemd)

```bash
git clone https://github.com/St1rben/vacancy-radar.git /opt/vacancy-bot
cd /opt/vacancy-bot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp .env.example .env
nano .env

# Проверка парсеров
./venv/bin/python smoke.py

# Установка как сервис
sudo cp vacancy_bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vacancy-bot
journalctl -u vacancy-bot -f
```

---

## 3. Запуск через Docker

```bash
cp .env.example .env && nano .env
docker compose up -d --build
docker compose logs -f
```

База данных SQLite хранится в примонтированной папке `./data`.

---

## 4. Тесты и диагностика

```bash
python -m unittest discover -s tests -v
python smoke.py
```
