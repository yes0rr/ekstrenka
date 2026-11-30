#!/usr/bin/env python3
"""Диагностика «Ошибки 500» в части испытаний/тестов. Ничего не меняет, только читает.

Запуск на сервере (одной командой, работает любым python — зависимости не нужны):

    cd /opt/ispytaniya && python3 tools/doctor.py

Отчёт печатается на экран и сохраняется в doctor_report.txt — его можно прислать целиком.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT: list[str] = []


def say(line: str = "") -> None:
    OUT.append(line)
    print(line)


def head(title: str) -> None:
    say("")
    say("=" * 72)
    say(title)
    say("=" * 72)


def run(cmd: list[str], timeout: int = 40) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (result.stdout or "") + (result.stderr or "")
    except Exception as error:  # noqa: BLE001 — диагностика не должна падать
        return f"(не удалось выполнить {' '.join(cmd)}: {error})"


# --------------------------------------------------------------- .env и настройки
def env_from_file() -> dict[str, str]:
    """Читаем .env сами: python-dotenv может быть не установлен."""
    values: dict[str, str] = {}
    path = ROOT / ".env"
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def mask(url: str) -> str:
    return re.sub(r"//([^:/@]+):[^@]*@", r"//\1:***@", url)


def database_url(env: dict[str, str]) -> tuple[str, str]:
    """(адрес, откуда взяли) — так же, как это делает приложение."""
    url = os.getenv("DATABASE_URL") or env.get("DATABASE_URL")
    source = "переменные окружения" if os.getenv("DATABASE_URL") else ".env"
    if url:
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+psycopg://", 1)
        elif url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url, source
    host = os.getenv("DB_HOST") or env.get("DB_HOST")
    if host:
        from urllib.parse import quote_plus

        user = quote_plus(os.getenv("DB_USER") or env.get("DB_USER", "postgres"))
        password = quote_plus(os.getenv("DB_PASSWORD") or env.get("DB_PASSWORD", ""))
        name = os.getenv("DB_NAME") or env.get("DB_NAME", "postgres")
        port = os.getenv("DB_PORT") or env.get("DB_PORT", "5432")
        sslmode = os.getenv("DB_SSLMODE") or env.get("DB_SSLMODE", "prefer")
        return (f"postgresql+psycopg://{user}:{password}@{host}:{port}/{name}"
                f"?sslmode={sslmode}"), ".env / окружение (DB_*)"
    return f"sqlite:///{ROOT / 'data' / 'app.db'}", "по умолчанию (SQLite-файл)"


def libpq_url(url: str) -> str:
    """Адрес для psql: без '+psycopg' и с ключом sslmode, который понимает libpq."""
    clean = url.replace("postgresql+psycopg://", "postgresql://").replace("postgresql+psycopg2://", "postgresql://")
    clean = re.sub(r"\?sslmode=(prefer|allow)\b", "?sslmode=require", clean)
    return clean


# --------------------------------------------------------------- части отчёта
def part_version() -> None:
    head("1. Версия кода на диске (а не в памяти процесса)")
    version = run([sys.executable, "-c",
                   "import sys; sys.path.insert(0, %r); "
                   "from backend.app.config import VERSION; print(VERSION)" % str(ROOT)]).strip()
    say(f"VERSION в коде: {version or '(не прочиталась — см. пункт 2)'}")
    text = (ROOT / "backend/app/routers/videoquiz.py").read_text(encoding="utf-8", errors="replace")
    for name, needle in [
        ("порядок вопросов как в файле", "picked = [q for q in quizedit"),
        ("повтор передачи результата", "_retry_hand_over"),
        ("длина разбора 6000", "[:6000]"),
    ]:
        say(f"  videoquiz.py · {name}: {'есть' if needle in text else 'НЕТ (старый файл!)'}")
    model = (ROOT / "backend/app/models.py").read_text(encoding="utf-8", errors="replace")
    say("  models.py · media_note = Text: " +
        ("есть" if "media_note: Mapped[str | None] = mapped_column(Text" in model else "НЕТ"))


def find_unit() -> str:
    """Имя службы: ispytaniya или ispytaniya.service (берём то, что реально есть)."""
    for name in ("ispytaniya", "ispytaniya.service"):
        if run(["systemctl", "show", name, "-p", "LoadState"]).strip().endswith("loaded"):
            return name
    found = run(["bash", "-lc", "grep -rl 'ispytaniya' /etc/systemd/system --include='*.service' | head -1"])
    if found.strip():
        return Path(found.strip()).name
    return "ispytaniya"


UNIT = "ispytaniya"


def part_python() -> None:
    head("2. Каким python работает сервис и какой запущен сейчас")
    say(f"сейчас запущен: {sys.executable}")
    unit = run(["systemctl", "show", UNIT, "-p", "ExecStart", "-p", "WorkingDirectory",
                "-p", "EnvironmentFiles"])
    for line in unit.splitlines():
        if line.strip():
            say(f"  {line.strip()}")
    exe = re.search(r"ExecStart=.*?(\S*python[\d.]*)", unit)
    if exe:
        say(f"  python сервиса: {exe.group(1)}")
        for module in ("dotenv", "fastapi", "sqlalchemy", "psycopg"):
            check = run([exe.group(1), "-c", f"import {module}; print('ok')"]).strip()
            say(f"    {module}: {'ok' if check == 'ok' else 'нет'}")
    else:
        say("  (служба не найдена — возможно, сервис называется иначе)")


def part_env(env: dict[str, str], url: str, source: str) -> None:
    head("3. Настройки базы: что видит приложение и что лежит в .env")
    say(f"Движок: {url.split(':', 1)[0]}")
    say(f"Адрес ({source}): {mask(url)}")
    if source == "по умолчанию (SQLite-файл)":
        say("  ВНИМАНИЕ: DATABASE_URL не найден ни в окружении, ни в .env —")
        say("  приложение возьмёт локальный SQLite-файл, а не Postgres.")
    keys = [k for k in env if k.startswith(("DATABASE_URL", "DB_"))]
    say("Переменные в .env: " + (", ".join(keys) if keys else "нет"))
    for key in keys:
        value = env[key]
        if "PASS" in key or key == "DATABASE_URL":
            value = mask(value)
        say(f"  {key} = {value}")
    unit = run(["systemctl", "show", "ispytaniya", "-p", "Environment"])
    say("Окружение службы: " + ("(пусто, берётся из .env)" if "Environment=" in unit and
                                 unit.strip().endswith("Environment=") else "задано — см. ниже"))
    for line in unit.splitlines():
        if line.startswith("Environment=") and len(line) > 15:
            values = " ".join(re.findall(r"(DATABASE_URL|DB_[A-Z]+)=", line))
            say(f"  задаёт: {values or '(другие переменные)'}")


def part_schema(url: str) -> None:
    head("4. Таблица attempts: длины полей и последние строки")
    try:
        sys.path.insert(0, str(ROOT))
        from sqlalchemy import create_engine, text

        engine = create_engine(url, future=True)
        try:                     # схема должна существовать, иначе читать нечего
            from backend.app.db import Base, init_db

            init_db()
        except Exception as error:  # noqa: BLE001
            say(f"(схему создать не удалось: {type(error).__name__})")
        is_sqlite = url.startswith("sqlite")
        with engine.connect() as conn:
            if is_sqlite:
                say("Движок SQLite: ограничение длины не проверяется, поэтому здесь")
                say("ошибка «value too long» не воспроизводится — она только на PostgreSQL.")
                for row in conn.execute(text("select name, type from pragma_table_info('attempts')")):
                    say(f"  {row[0]}: {row[1]}")
            else:
                rows = conn.execute(text(
                    "select column_name, data_type, character_maximum_length "
                    "from information_schema.columns where table_name='attempts' "
                    "order by ordinal_position")).all()
                if not rows:
                    say("Таблицы attempts нет — схема не создана (init_db ещё не проходил).")
                for name, dtype, length in rows:
                    say(f"  {name}: {dtype}" + (f"({length})" if length else ""))
                    if name == "media_note" and length and length < 4000:
                        say("  >>> ВОТ ПРИЧИНА «Ошибки 500»: media_note короче разбора ответов.")
                        say("      PostgreSQL не обрезает строку, а падает. Лечится так:")
                        say('      ALTER TABLE attempts ALTER COLUMN media_note TYPE TEXT;')
            total = conn.execute(text("select count(*) from attempts")).scalar()
            say(f"Строк в attempts: {total}")
            worst = conn.execute(text(
                "select id, length(media_note) from attempts where media_note is not null "
                "order by length(media_note) desc limit 3")).all()
            say("Самый длинный разбор: " +
                (", ".join(f"#{i} = {n} символов" for i, n in worst) if worst else "нет данных"))
            if worst and worst[0][1] and worst[0][1] > 255 and is_sqlite:
                say(f"  >>> {worst[0][1]} символов не влезет в varchar(255): на PostgreSQL это")
                say("      «value too long» и «Ошибка 500». Здесь SQLite, потому и не падает.")
    except Exception as error:  # noqa: BLE001
        say(f"ОШИБКА чтения базы: {type(error).__name__}: {str(error)[:500]}")
        say("Если в тексте «value too long for type character varying» — причина найдена.")


def part_logs() -> None:
    head("5. Журнал сервиса: последние ошибки и трассировки")
    say(f"$ systemctl is-active {UNIT} → {run(['systemctl', 'is-active', UNIT]).strip()}")
    text = run(["journalctl", "-u", UNIT, "-n", "600", "--no-pager"])
    keep = [ln for ln in text.splitlines()
            if re.search(r"500 Internal|Traceback|Error|передача результата|OperationalError|DataError|StringDataRightTruncation", ln)]
    say("\n".join(keep[-45:]) or "(в последних 600 строках ошибок нет)")


def part_dry_run() -> None:
    head("6. Сухой прогон: пройти тест и завершить (через приложение, как браузер)")
    say("(добавит демо-учащегося doctor@example.com и одну попытку — это безопасно)")
    code = r"""
import sys
sys.path.insert(0, %r)
from fastapi.testclient import TestClient
from backend.app.main import app

answers = [
    "на этапе Ви/бриф/исследования дыхательной системы",
    "аускультация легких — жесткое дыхание, выдох резко затруднен, сухие хрипы",
    "на этапе Ви/бриф/исследования дыхательной системы",
    "аускультация легких — жесткое дыхание, выдох резко затруднен, сухие хрипы",
    "нет отека квинке, губы и язык не отечны, нет стридора и отека гортани, нет сыпи, "
    "АД нормальное, белое пятно 2 секунды",
]
with TestClient(app) as c:
    c.post("/register", data={"email": "doctor@example.com", "full_name": "Доктор Проверкин",
                              "password": "password123", "role": "student"})
    c.post("/login", data={"email": "doctor@example.com", "password": "password123"})
    start = c.post("/api/video-quiz/start", json={"test": "diag_bos", "mode": "testing"})
    print("start:", start.status_code)
    data = start.json()
    print("порядок вопросов:", [i["id"] for i in data.get("items", [])])
    for n, item in enumerate(data.get("items", [])):
        r = c.post("/api/video-quiz/answer", json={"run_id": data["run_id"],
                                                   "question_id": item["id"],
                                                   "text": answers[n %% len(answers)]})
        print("  вопрос", n + 1, ":", r.status_code)
    fin = c.post("/api/video-quiz/finish", json={"run_id": data["run_id"]})
    print("finish:", fin.status_code, (str(fin.json().get("percent")) + " %%") if fin.status_code == 200 else fin.text[:400])
    hist = c.get("/api/video-quiz/results")
    print("история:", hist.status_code, len(hist.json().get("items", [])), "строк")
""" % str(ROOT)
    result = run([sys.executable, "-c", code], timeout=120)
    say(result.strip() or "(нет вывода)")
    if "Traceback" in result or "finish: 5" in result:
        say(">>> Ошибка воспроизвелась здесь — её текст выше и есть причина.")


def main() -> None:
    say(f"Отчёт от {datetime.now():%Y-%m-%d %H:%M:%S} · папка {ROOT} · python {sys.version.split()[0]}")
    global UNIT
    UNIT = find_unit()
    say(f"Служба: {UNIT}")
    env = env_from_file()
    url, source = database_url(env)
    part_version()
    part_python()
    part_env(env, url, source)
    part_schema(url)
    part_logs()
    part_dry_run()

    report = ROOT / "doctor_report.txt"
    report.write_text("\n".join(OUT), encoding="utf-8")
    say("")
    say(f"Отчёт сохранён: {report}")
    if source != "по умолчанию (SQLite-файл)":
        say("")
        say("Если media_note всё ещё varchar(255) — применить правку одной командой")
        say("(пароль не печатается, берётся из .env):")
        say('  cd /opt/ispytaniya && bash tools/fix_media_note.sh')


if __name__ == "__main__":
    main()
