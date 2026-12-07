"""Excel-хранилище заявок и бронирование слотов.

Файл создаётся автоматически. Доступ к нему должен быть только у методиста/администратора.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook, Workbook

from knowledge import SLOTS, age_group
from security import safe_cell

LEAD_HEADERS = [
    "ID_заявки",
    "Дата_создания",
    "Имя",
    "Возраст_ребёнка",
    "День_недели",
    "Время_МСК",
    "Наставник (роль)",
    "Возрастная_группа",
    "Канал_связи",
    "Контакт",
    "Статус",
    "Комментарий",
]

SCHEDULE_HEADERS = [
    "День",
    "Время_МСК",
    "Возрастная_группа",
    "Наставник (роль)",
    "Статус",
    "ID_заявки",
    "Дата_урок (опционально)",
]


@dataclass(frozen=True)
class LeadResult:
    ok: bool
    lead_id: str | None = None
    reason: str = ""
    mentor: str = ""


class LeadStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._ensure_file()

    def _ensure_file(self) -> None:
        with self._lock:
            if self.path.exists():
                wb = load_workbook(self.path)
                changed = False
                if "Заявки" not in wb.sheetnames:
                    ws = wb.create_sheet("Заявки")
                    ws.append(LEAD_HEADERS)
                    changed = True
                if "Расписание" not in wb.sheetnames:
                    ws = wb.create_sheet("Расписание")
                    ws.append(SCHEDULE_HEADERS)
                    changed = True
                if changed:
                    self._save(wb)
                return

            wb = Workbook()
            ws = wb.active
            ws.title = "Заявки"
            ws.append(LEAD_HEADERS)
            schedule = wb.create_sheet("Расписание")
            schedule.append(SCHEDULE_HEADERS)
            for (day, time), info in SLOTS.items():
                schedule.append([
                    day,
                    time,
                    info["group"],
                    info["mentor"],
                    info["status"],
                    "",
                    "",
                ])
            self._save(wb)

    def _save(self, wb: Workbook) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        wb.save(tmp)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass  # На Windows права задаются ACL, это задокументировано в SECURITY.md

    def is_slot_free(self, day: str, time: str, age: int) -> bool:
        with self._lock:
            wb = load_workbook(self.path, read_only=True, data_only=True)
            try:
                ws = wb["Расписание"]
                group = age_group(age)
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or len(row) < 6 or not row[0] or not row[1]:
                        continue
                    if str(row[0]).strip() == day and str(row[1]).strip() == time:
                        return (
                            str(row[2]).strip() == group
                            and str(row[4]).strip().lower() == "свободно"
                            and not str(row[5] or "").strip()
                        )
                return False
            finally:
                wb.close()

    def free_slots(self, age: int) -> list[dict[str, str]]:
        group = age_group(age)
        with self._lock:
            wb = load_workbook(self.path, read_only=True, data_only=True)
            try:
                ws = wb["Расписание"]
                result = []
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or len(row) < 7:
                        continue
                    if (
                        str(row[2]).strip() == group
                        and str(row[4]).strip().lower() == "свободно"
                        and not str(row[5] or "").strip()
                    ):
                        result.append(
                            {
                                "day": str(row[0]).strip(),
                                "time": str(row[1]).strip(),
                                "mentor": str(row[3]).strip(),
                                "date": str(row[6] or "").strip(),
                            }
                        )
                return result
            finally:
                wb.close()

    def create_lead(
        self,
        *,
        name: str,
        age: int,
        day: str,
        time: str,
        channel: str,
        contact: str,
        comment: str = "",
    ) -> LeadResult:
        """Атомарно: проверяет слот, помечает его занятым и пишет заявку."""
        with self._lock:
            wb = load_workbook(self.path)
            schedule = wb["Расписание"]
            leads = wb["Заявки"]

            target_row = None
            for row in range(2, schedule.max_row + 1):
                if (
                    str(schedule.cell(row, 1).value or "").strip() == day
                    and str(schedule.cell(row, 2).value or "").strip() == time
                ):
                    target_row = row
                    break

            if target_row is None:
                return LeadResult(False, reason="Слот не найден в расписании")

            group = age_group(age)
            if str(schedule.cell(target_row, 3).value or "").strip() != group:
                return LeadResult(False, reason="Слот не подходит по возрасту")
            if str(schedule.cell(target_row, 5).value or "").strip().lower() != "свободно":
                return LeadResult(False, reason="Слот уже занят")
            if str(schedule.cell(target_row, 6).value or "").strip():
                return LeadResult(False, reason="Слот уже занят другой заявкой")

            lead_id = self._next_lead_id(leads)
            created = datetime.now().strftime("%Y-%m-%d %H:%M")
            mentor = str(schedule.cell(target_row, 4).value or "").strip()

            leads.append([
                lead_id,
                created,
                safe_cell(name, 100),
                age,
                safe_cell(day, 30),
                safe_cell(time, 10),
                safe_cell(mentor, 100),
                group,
                safe_cell(channel, 30),
                safe_cell(contact, 200),
                "Новая",
                safe_cell(comment, 200),
            ])

            schedule.cell(target_row, 5, "Занято")
            schedule.cell(target_row, 6, lead_id)

            self._save(wb)
            return LeadResult(True, lead_id=lead_id, mentor=mentor)

    @staticmethod
    def _next_lead_id(ws) -> str:
        year = datetime.now().strftime("%Y")
        prefix = f"НС-{year}-"
        max_num = 0
        for row in ws.iter_rows(min_row=2, values_only=True):
            value = str(row[0] or "") if row else ""
            if value.startswith(prefix):
                tail = value[len(prefix):]
                if tail.isdigit():
                    max_num = max(max_num, int(tail))
        return f"{prefix}{max_num + 1:04d}"
