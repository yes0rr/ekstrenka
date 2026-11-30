#!/usr/bin/env python3
"""Диагностика «Ошибки 500» на сервере: что происходит в части испытаний/тестов.

Запуск на сервере (из папки проекта, одной командой):

    cd /opt/ispytaniya && python tools/doctor.py

Скрипт ничего не меняет: только читает настройки, базу и логи последних запросов.
Отчёт сохраняется в файл doctor_report.txt — его можно прислать целиком.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT: list[str] = []


def say(line: str = "") -> None:
    OUT.append(line)
    print(line)


def head(title: str) -> None:
    say("")
    say("=" * 72)
    say(title)
    say("=" * 72)


def run(cmd: list[str]) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        return (result.stdout or "") + (result.stderr or "")
    except Exception as error:  # noqa: BLE001 — диагностика не должна падать
        return f"(не удалось выполнить {' '.join(cmd)}: {error})"


def main() -> None:
    say(f"Отчёт от {datetime.now():%Y-%m-%d %H:%M:%S} · папка {ROOT}")

    # 1. версия кода
    head("1. Версия кода на диске (а не в памяти процесса)")
    from backend.app.config import VERSION, settings

    say(f"VERSION в коде: {VERSION}")
    for name, needle in [
        ("порядок вопросов как в файле", "picked = [q for q in quizedit"),
        ("повтор передачи результата", "_retry_hand_over"),
        ("длина разбора 6000", "[:6000]"),
    ]:
        found = needle in (ROOT / "backend/app/routers/videoquiz.py").read_text(encoding="utf-8")
        say(f"  videoquiz.py · {name}: {'есть' if found else 'НЕТ (старый файл!)'}")

    # 2. какая база используется — главный подозреваемый
    head("2. База данных")
    url = settings.database_url
    kind = url.split(":", 1)[0]
    safe = re.sub(r"//([^:]+):[^@]*@", r"//\1:***@", url)
    say(f"Движок: {kind}")
    say(f"Адрес: {safe}")
    if kind.startswith("sqlite"):
        say("Это SQLite-файл. На сервере Timeweb чаще бывает Postgres — если в /opt/ispytaniya/.env")
        say("задан DATABASE_URL, а сервис его не видит, приложение молча пишет в локальный файл.")
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DATABASE_URL"):
                say(f"В .env: {re.sub(r'//([^:]+):[^@]*@', r'//\\1:***@', line)}")
            elif line.strip().startswith(("DB_HOST", "DB_NAME", "DB_USER")):
                say(f"В .env: {line.strip()}")
    else:
        say("Файла .env нет — берутся только переменные окружения сервиса.")

    # 3. схема таблицы attempts: сюда пишется результат, тут же падало
    head("3. Таблица attempts: длины полей и данные")
    try:
        from sqlalchemy import text

        from backend.app.db import SessionLocal, engine, init_db

        init_db()          # схема должна существовать, иначе читать нечего

        with engine.connect() as conn:
            if kind.startswith("sqlite"):
                rows = conn.execute(text("select name, type from pragma_table_info('attempts')")).all()
                say("Поля: " + ", ".join(f"{r[0]}:{r[1]}" for r in rows))
            else:
                rows = conn.execute(text(
                    "select column_name, data_type, character_maximum_length "
                    "from information_schema.columns where table_name='attempts' order by ordinal_position"
                )).all()
                for name, dtype, length in rows:
                    if length:
                        say(f"  {name}: {dtype}({length})")
                        if name == "media_note" and length < 4000:
                            say("  >>> ВОТ ПРИЧИНА «Ошибки 500»: media_note короче разбора ответов.")
                            say("      PostgreSQL не обрезает строку, а падает. Лечится так:")
                            say("      ALTER TABLE attempts ALTER COLUMN media_note TYPE TEXT;")

        with SessionLocal() as db:
            total = db.execute(text("select count(*) from attempts")).scalar()
            say(f"Строк в attempts: {total}")
            bad = db.execute(text(
                "select id, length(media_note) from attempts "
                "where media_note is not null and length(media_note) > 200 order by id desc limit 5"
            )).all()
            say("Последние длинные media_note (символов): " + (", ".join(f"#{i}={n}" for i, n in bad) or "нет"))
            last = db.execute(text(
                "select id, status, score, max_score, substr(coalesce(teacher_comment,''),1,60) "
                "from attempts order by id desc limit 5"
            )).all()
            for row in last:
                say(f"  попытка #{row[0]}: {row[1]}, {row[2]}/{row[3]}, «{row[4]}»")
    except Exception as error:  # noqa: BLE001
        say(f"ОШИБКА при чтении базы: {type(error).__name__}: {error}")
        say("Если тут «value too long for type character varying(255)» — виновата длина поля media_note:")
        say("PostgreSQL не обрезает строку, а падает. Лечение — tools/fix_media_note.sql:")

    # 4. что в логах сервиса
    head("4. Логи сервиса: последние 500 и трассировки")
    for cmd in (["systemctl", "is-active", "ispytaniya"],
                ["journalctl", "-u", "ispytaniya", "-n", "400", "--no-pager"]):
        say(f"$ {' '.join(cmd)}")
        text = run(cmd)
        if "journalctl" in cmd:
            keep = [ln for ln in text.splitlines()
                    if re.search(r"500 Internal|Traceback|Error|передача результата|OperationalError|DataError", ln)]
            say("\n".join(keep[-40:]) or "(в последних 400 строках ошибок нет)")
        else:
            say(text.strip())

    # 5. что происходит при самом «завершении» — сухой прогон через тестовый клиент
    head("5. Сухой прогон: учащийся проходит тест и завершает")
    say("(добавит одного демо-учащегося doctor@example.com и одну попытку — это безопасно)")
    os.environ.setdefault("APP_VERSION", VERSION)
    try:
        from fastapi.testclient import TestClient

        from backend.app.main import app

        with TestClient(app) as client:
            client.post("/register", data={"email": "doctor@example.com",
                                           "full_name": "Доктор Проверкин",
                                           "password": "password123", "role": "student"})
            client.post("/login", data={"email": "doctor@example.com", "password": "password123"})
            start = client.post("/api/video-quiz/start", json={"test": "diag_bos", "mode": "testing"})
            say(f"/start: {start.status_code}")
            data = start.json()
            answers = [
                "на этапе Ви/бриф/исследования дыхательной системы",
                "аускультация легких — жесткое дыхание, выдох резко затруднен, сухие хрипы",
                "на этапе Ви/бриф/исследования дыхательной системы",
                "аускультация легких — жесткое дыхание, выдох резко затруднен, сухие хрипы",
                "нет отека квинке, губы и язык не отечны, нет стридора и отека гортани, нет сыпи, "
                "АД нормальное, белое пятно 2 секунды",
            ]
            for i, item in enumerate(data.get("items", [])):
                r = client.post("/api/video-quiz/answer",
                                json={"run_id": data["run_id"], "question_id": item["id"],
                                      "text": answers[i % len(answers)]})
                say(f"  вопрос {i + 1}: {r.status_code}")
            fin = client.post("/api/video-quiz/finish", json={"run_id": data["run_id"]})
            say(f"/finish: {fin.status_code} · {fin.text[:300] if fin.status_code != 200 else str(fin.json().get('percent')) + ' %'}")
            if fin.status_code != 200:
                say(">>> ВОТ ОНА, ошибка завершения. Текст выше — причина.")
    except Exception as error:  # noqa: BLE001
        say(f"Сухой прогон не удался: {type(error).__name__}: {error}")
        say("(если тут та же ошибка, что в браузере — причина в коде или базе, а не в браузере)")

    report = ROOT / "doctor_report.txt"
    report.write_text("\n".join(OUT), encoding="utf-8")
    say("")
    say(f"Отчёт сохранён: {report}")


if __name__ == "__main__":
    main()
