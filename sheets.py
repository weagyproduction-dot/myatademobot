import logging
import gspread
from gspread.utils import rowcol_to_a1

log = logging.getLogger("myata.sheets")

GUEST_HEAD = ["Telegram ID", "Username", "Имя", "Телефон", "В боте с", "Последняя активность",
              "Всего броней", "Визитов (пришёл)", "Отмен / отказов", "Неявок", "Заметка (заполняют сотрудники)"]
BOOK_HEAD = ["№", "Создана", "Дата", "Время", "Столик", "Гостей", "Имя", "Телефон", "Telegram",
             "Комментарий", "Депозит / аренда, ₽/час", "Статус", "Обработал"]
GUEST_AUTO = len(GUEST_HEAD) - 1


class Sheets:
    def __init__(self, creds, sheet_id: str):
        self.sh = gspread.authorize(creds).open_by_key(sheet_id)
        self.guests = self._ws("Гости", GUEST_HEAD)
        self.books = self._ws("Брони", BOOK_HEAD)

    def _ws(self, title, head):
        try:
            return self.sh.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.sh.add_worksheet(title, rows=1000, cols=len(head))
            ws.update(range_name="A1", values=[head], value_input_option="RAW")
            ws.freeze(rows=1)
            ws.format("1:1", {"textFormat": {"bold": True}})
            return ws

    @staticmethod
    def _upsert(ws, key, row, ncols):
        ids = ws.col_values(1)
        if str(key) in ids:
            n = ids.index(str(key)) + 1
            ws.update(range_name=f"{rowcol_to_a1(n, 1)}:{rowcol_to_a1(n, ncols)}",
                      values=[row[:ncols]], value_input_option="RAW")
        else:
            ws.append_row(row, value_input_option="RAW")

    def sync(self, guest_row=None, booking_row=None):
        if guest_row:
            self._upsert(self.guests, guest_row[0], guest_row, GUEST_AUTO)
        if booking_row:
            self._upsert(self.books, booking_row[0], booking_row, len(BOOK_HEAD))

    def rebuild(self, guest_rows, booking_rows):
        old = self.guests.get_all_values()[1:]
        notes = {r[0]: r[GUEST_AUTO] for r in old if len(r) > GUEST_AUTO}
        rows = [r + [notes.get(str(r[0]), "")] for r in guest_rows]
        for ws, head, data in ((self.guests, GUEST_HEAD, rows), (self.books, BOOK_HEAD, booking_rows)):
            ws.clear()
            ws.update(range_name="A1", values=[head] + data, value_input_option="RAW")
