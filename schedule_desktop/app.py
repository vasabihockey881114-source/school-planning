import os, sys, re, json, sqlite3, shutil, hashlib, hmac, secrets, time, glob, tempfile, webbrowser
from html import escape
from pathlib import Path
from collections import Counter
from datetime import date, datetime, timedelta
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import tkinter.font as tkfont
import generator as G

APP = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
RES = getattr(sys, "_MEIPASS", APP)
DB, BELLS = os.path.join(APP, "school.db"), os.path.join(APP, "bells.json")
DAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота"]
SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб"]

def ndays():
    """5 или 6: шестидневка, если в расписании есть уроки в субботу."""
    try: return 6 if q("SELECT 1 FROM schedule WHERE LOWER(day)='суббота' LIMIT 1") else 5
    except Exception: return 5

def short_day(name):
    i = next((k for k, x in enumerate(DAYS) if x.lower() == (name or "").strip().lower()), None)
    return SHORT[i] if i is not None else (name or "")[:2]
BLUE, INK, BG = "#0c5ac8", "#0d2150", "#f1f4f9"

# ---------- данные (та же school.db, что у бота) ----------
def q(sql, args=()):
    c = sqlite3.connect(DB)
    try:
        r = c.execute(sql, args).fetchall(); c.commit(); return r
    finally: c.close()

def init_db():
    q("""CREATE TABLE IF NOT EXISTS schedule(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, lesson INTEGER,
         class_name TEXT, subject TEXT, cabinet TEXT, teacher TEXT DEFAULT '')""")
    q("""CREATE TABLE IF NOT EXISTS schedule_changes(id INTEGER PRIMARY KEY AUTOINCREMENT, class_name TEXT,
         day TEXT, lesson INTEGER, teacher TEXT, cabinet TEXT, valid_date TEXT)""")

GEN = {  # таблицы с данными для составления расписания: колонки, заголовки, ширины
    "gen_teachers": (("name", "subjects", "classes"), ("Учитель", "Предметы (через запятую)", "Классы (через запятую)"), (260, 230, 280)),
    "gen_rooms": (("name", "subject"), ("Кабинет", "Предмет (если кабинет специальный)"), (200, 280)),
    "gen_plan": (("subject", "g5", "g6", "g7", "g8", "g9", "g10", "g11"), ("Предмет", "5", "6", "7", "8", "9", "10", "11"), (200,) + (55,) * 7),
    "gen_pairs": (("class_name", "subjects"), ("Класс", "Два предмета, которые идут одновременно у половин класса (через «/»)"), (120, 480)),
    "gen_limits": (("grade", "week"), ("Параллель", "Макс. уроков в неделю"), (140, 220)),
}

def gen_init():
    for t, (cols, _, _) in GEN.items():
        q(f"CREATE TABLE IF NOT EXISTS {t}(id INTEGER PRIMARY KEY AUTOINCREMENT, {','.join(c + ' TEXT' for c in cols)})")

def gen_replace(table, rows):
    cols = GEN[table][0]; q(f"DELETE FROM {table}")
    for r in rows: q(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", list(r))

EXTRA = set()  # новые классы, в которых ещё нет уроков

def classes(): return sorted({r[0] for r in q("SELECT DISTINCT class_name FROM schedule")} | EXTRA)

def week_dates():
    t = date.today(); w = t.weekday()
    m = t + timedelta(days=7 - w if w >= ndays() else -w)
    return [m + timedelta(days=i) for i in range(ndays())]

def bells():
    try: return json.load(open(BELLS, encoding="utf-8"))
    except Exception: return {}

def effective(d):
    """Расписание на дату с учётом замен."""
    ch = {(r[0].lower(), r[1]): r for r in q(
        "SELECT class_name,lesson,teacher,cabinet FROM schedule_changes WHERE valid_date=?", (d.isoformat(),))}
    out = []
    for les, cls, subj, cab, tea in q(
            "SELECT lesson,class_name,subject,cabinet,teacher FROM schedule WHERE LOWER(day)=LOWER(?) ORDER BY lesson",
            (DAYS[d.weekday()],)):
        r = dict(lesson=les, cls=cls, subject=subj, cab=cab or "", teacher=tea or "", changed=False, old_t="", old_c="")
        c = ch.get((cls.lower(), les))
        if c:
            r.update(changed=True, old_t=r["teacher"], old_c=r["cab"])
            if c[2]: r["teacher"] = c[2]
            if c[3]: r["cab"] = c[3]
        out.append(r)
    return out

def free(d, lesson, cls, absent=""):
    rows = [r for r in effective(d) if r["lesson"] == lesson and r["cls"].lower() != cls.lower()]
    at = {r[0].strip() for r in q("SELECT teacher FROM schedule") if r[0] and r[0].strip()}
    ac = {r[0].strip() for r in q("SELECT cabinet FROM schedule") if r[0] and r[0].strip()}
    return (sorted(at - {r["teacher"].strip() for r in rows} - {absent.strip()}),
            sorted(ac - {r["cab"].strip() for r in rows}))

def del_change(cls, d, lesson):
    q("DELETE FROM schedule_changes WHERE LOWER(class_name)=LOWER(?) AND valid_date=? AND lesson=?", (cls, d, lesson))

def set_change(cls, d, lesson, teacher, cab):
    del_change(cls, d.isoformat(), lesson)
    q("INSERT INTO schedule_changes(class_name,day,lesson,teacher,cabinet,valid_date) VALUES(?,?,?,?,?,?)",
      (cls, DAYS[d.weekday()], lesson, teacher, cab, d.isoformat()))

def all_changes():
    q("DELETE FROM schedule_changes WHERE valid_date < ?", ((date.today() - timedelta(days=30)).isoformat(),))
    return q("""SELECT c.class_name,c.valid_date,c.lesson,s.subject,s.teacher,c.teacher,s.cabinet,c.cabinet
        FROM schedule_changes c LEFT JOIN schedule s ON LOWER(s.class_name)=LOWER(c.class_name)
        AND LOWER(s.day)=LOWER(c.day) AND s.lesson=c.lesson WHERE c.valid_date >= ?
        ORDER BY c.valid_date,c.class_name,c.lesson""", ((date.today() - timedelta(days=7)).isoformat(),))

def lesson_rows(cls, day):
    return q("SELECT id,lesson,subject,teacher,cabinet FROM schedule WHERE LOWER(class_name)=LOWER(?) AND LOWER(day)=LOWER(?) ORDER BY lesson", (cls, day))

def add_lesson(day, les, cls, subj, cab, tea):
    q("INSERT INTO schedule(day,lesson,class_name,subject,cabinet,teacher) VALUES(?,?,?,?,?,?)", (day, les, cls.lower(), subj, cab, tea))

def update_lesson(rid, les, subj, cab, tea):
    q("UPDATE schedule SET lesson=?,subject=?,cabinet=?,teacher=? WHERE id=?", (les, subj, cab, tea, rid))

def conflicts(day, les, cls, tea, cab):
    out = []
    for c, t, k in q("SELECT class_name,teacher,cabinet FROM schedule WHERE LOWER(day)=LOWER(?) AND lesson=? AND LOWER(class_name)!=LOWER(?)", (day, les, cls)):
        if set(G.split_names(tea)) & set(G.split_names(t)): out.append(f"Учитель {tea} в это время уже ведёт урок у {c.upper()}")
        if set(G.split_names(cab)) & set(G.split_names(k)): out.append(f"Кабинет {cab} в это время занят классом {c.upper()}")
    return out

def save_bells(b): json.dump(b, open(BELLS, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

BACKUP_KEEP = 30
BACKUP_LABELS = {"start": "при запуске программы", "before_apply": "перед применением расписания", "before_import": "перед загрузкой из Excel",
                 "manual": "вручную", "before_restore": "перед восстановлением"}

def backup_dir():
    d = os.path.join(os.path.dirname(os.path.abspath(DB)), "backups"); os.makedirs(d, exist_ok=True); return d

def backup_db(tag="manual"):
    """Копия school.db в папку backups; хранятся последние 30."""
    if not os.path.exists(DB): return None
    d = backup_dir(); path = os.path.join(d, f"school_{datetime.now():%Y-%m-%d_%H-%M-%S}_{tag}.db"); n = 1
    while os.path.exists(path): n += 1; path = os.path.join(d, f"school_{datetime.now():%Y-%m-%d_%H-%M-%S}_{tag}_{n}.db")
    src, dst = sqlite3.connect(DB), sqlite3.connect(path)
    try: src.backup(dst)
    finally: dst.close(); src.close()
    for old in sorted(glob.glob(os.path.join(d, "school_*.db")))[:-BACKUP_KEEP]:
        try: os.remove(old)
        except OSError: pass
    return path

def list_backups():
    out = []
    for f in sorted(glob.glob(os.path.join(backup_dir(), "school_*.db")), reverse=True):
        m = re.match(r"school_(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})_(.+)\.db$", os.path.basename(f))
        if m: out.append((f, f"{m[3]}.{m[2]}.{m[1]} {m[4]}:{m[5]}:{m[6]}", BACKUP_LABELS.get(re.sub(r"_\d+$", "", m[7]), m[7]), os.path.getsize(f)))
    return out

def restore_backup(path):
    tmp = path + ".restore"; shutil.copy(path, tmp)            # копия нужна, чтобы ротация не удалила восстанавливаемый файл
    try:
        backup_db("before_restore")
        src, dst = sqlite3.connect(tmp), sqlite3.connect(DB)
        try: src.backup(dst)
        finally: dst.close(); src.close()
    finally: os.remove(tmp)

def teacher_profile():
    """учитель -> {'subj': предметы, 'cls': классы} по расписанию и по данным для составления."""
    prof = {}
    def get(n): return prof.setdefault(S(n), {"subj": set(), "cls": set()})
    for sub, cls, tea in q("SELECT subject,class_name,teacher FROM schedule"):
        for tn in [x.strip() for x in S(tea).split("/") if x.strip()]: p = get(tn); p["subj"].add(G.canon(sub)); p["cls"].add(S(cls).lower())
    try:
        for name, sub, cls in q("SELECT name,subjects,classes FROM gen_teachers"):
            if S(name): p = get(name); p["subj"] |= G.subjects(sub); p["cls"] |= set(G.class_list(cls))
    except sqlite3.Error: pass
    return prof

def sub_candidates(d, les, cls, subject, absent):
    """Свободные учителя на урок: (ранг, нагрузка в этот день, имя, почему подходит). Ранг 0 — ведёт этот предмет, 1 — этот класс, 2 — другое."""
    eff = effective(d); busy = {n for r in eff if r["lesson"] == les for n in G.split_names(r["teacher"])}
    load = Counter(n for r in eff for n in G.split_names(r["teacher"])); key = G.canon(subject); out = []
    for t, p in teacher_profile().items():
        if t.lower() in busy or t.lower() == S(absent).lower(): continue
        rank = 0 if key in p["subj"] else (1 if S(cls).lower() in p["cls"] else 2)
        out.append((rank, load.get(t.lower(), 0), t, ("тот же предмет", "ведёт этот класс", "другой предмет")[rank]))
    return sorted(out)

def read_xlsx(path):
    try: from openpyxl import load_workbook
    except ImportError: raise ValueError("Установите openpyxl: pip install openpyxl")
    try: return list(load_workbook(path, data_only=True).active.iter_rows(values_only=True))
    except Exception: raise ValueError("Не удалось прочитать Excel-файл")

S = lambda v: "" if v is None else str(v).strip()

SKIP = {"", "каб", "каб.", "кабинет", "учитель", "предмет", "урок", "день"}

def parse_schedule(rows):
    """Находит шапку сам: строку со словом «День» (или первую строку с названиями классов)."""
    dl = {d.lower() for d in DAYS}; hdr = None
    for i, r in enumerate(rows):
        if r and S(r[0]).lower() == "день": hdr = i; break
    if hdr is None:
        for i, r in enumerate(rows):
            if (len(r) > 2 and S(r[2]) and S(r[0]).lower() not in dl and not S(r[0]).isdigit()
                    and not S(r[1]).replace(".0", "").isdigit()): hdr = i; break
    if hdr is None: raise ValueError("Не найдена строка с названиями классов (в ней должно быть слово «День»)")
    h = rows[hdr]
    cols = [(S(h[c]).lower(), c) for c in range(2, len(h)) if S(h[c]).lower() not in SKIP]
    if not cols: raise ValueError("В шапке не найдено ни одного класса")
    items = []
    for r in rows[hdr + 1:]:
        day = next((d for d in DAYS if d.lower() == S(r[0]).lower()), None) if r else None
        try: les = int(float(S(r[1])))
        except Exception: continue
        if not day: continue
        g = lambda i: S(r[i]) if i < len(r) else ""
        for cls, c in cols:
            if g(c): items.append((day, les, cls, g(c), g(c + 1), g(c + 2)))
    return items, cols

def import_schedule(path):
    items, cols = parse_schedule(read_xlsx(path))
    if not items: raise ValueError("Не найдено ни одного урока. Старое расписание не тронуто.")
    backup_db("before_import")
    con = sqlite3.connect(DB); con.execute("DELETE FROM schedule")
    con.executemany("INSERT INTO schedule(day,lesson,class_name,subject,cabinet,teacher) VALUES(?,?,?,?,?,?)", items)
    con.commit(); con.close(); log_change("", "", 0, "Расписание полностью заменено загрузкой из Excel")
    return len(items), len(cols)

def import_bells(path):
    b = {}
    for r in read_xlsx(path)[1:]:
        try:
            if r[0] is not None and S(r[1]): b[str(int(r[0]))] = S(r[1])
        except Exception: continue
    if not b: raise ValueError("В файле не найдено расписание звонков")
    json.dump(b, open(BELLS, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return len(b)

def export_schedule_xlsx(path, rows=None):
    """Выгрузка расписания в Excel в том же формате, что принимает «Загрузить расписание»."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    rows = rows if rows is not None else q("SELECT day,lesson,class_name,subject,cabinet,teacher FROM schedule")
    if not rows: raise ValueError("Расписание пустое")
    norm = lambda d: next((x for x in DAYS if x.lower() == (d or "").strip().lower()), None)
    cl = sorted({r[2] for r in rows}, key=lambda c: (G.grade(c) or 99, c)); P = max(r[1] for r in rows)
    idx = {(norm(r[0]), r[1], r[2]): r for r in rows}
    wb = Workbook(); ws = wb.active; ws.title = "Расписание"
    ws.append(["День", "Урок"] + [x for c in cl for x in (c.upper(), "каб", "учитель")])
    thin, thick = Side(style="thin", color="BBBBBB"), Side(style="medium", color="0C5AC8")
    for d in DAYS[:6 if any(norm(r[0]) == "Суббота" for r in rows) else 5]:
        for n in range(1, P + 1):
            ws.append([d, n] + [x for c in cl for x in ((idx[(d, n, c)][3], idx[(d, n, c)][4], idx[(d, n, c)][5]) if (d, n, c) in idx else ("", "", ""))])
    for row in ws.iter_rows():
        for c in row:
            c.border = Border(left=thin, right=thin, bottom=thin, top=thick if c.row > 1 and ws.cell(c.row, 2).value == 1 else thin)
            c.alignment = Alignment(vertical="center", wrap_text=True)
            if c.row == 1: c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="0C5AC8")
            elif c.column <= 2: c.font = Font(bold=True)
    for i in range(1, ws.max_column + 1):
        ws.column_dimensions[get_column_letter(i)].width = 14 if i == 1 else 6 if i == 2 else (22, 7, 26)[(i - 3) % 3]
    ws.freeze_panes = "C2"; wb.save(path)

def known_options(rows):
    """Предметы, учителя и кабинеты, которые уже встречаются в расписании или в данных для составления."""
    uniq = lambda vals: sorted({S(v) for v in vals if S(v)}, key=str.lower)
    try: gt, gr, gp = ([r[0] for r in q(f"SELECT {c} FROM {t}")] for c, t in (("name", "gen_teachers"), ("name", "gen_rooms"), ("subject", "gen_plan")))
    except sqlite3.Error: gt = gr = gp = []
    return dict(subjects=uniq([r[3] for r in rows] + gp), teachers=uniq([r[5] for r in rows] + gt), cabinets=uniq([r[4] for r in rows] + gr))

class DBSource:
    """Таблица работает с текущим расписанием в базе."""
    def load(self):
        out = {}
        for rid, day, les, cls, subj, cab, tea in q("SELECT id,day,lesson,class_name,subject,cabinet,teacher FROM schedule"):
            d = next((i for i, x in enumerate(DAYS) if x.lower() == (day or "").strip().lower()), None)
            if d is not None: out[(cls, d, les)] = dict(id=rid, subject=subj or "", cabinet=cab or "", teacher=tea or "")
        return out
    def _row(self, rid):
        r = q("SELECT class_name,day,lesson,subject,teacher,cabinet FROM schedule WHERE id=?", (rid,)); return r[0] if r else None
    def move(self, a, adst, b, bdst):
        ra, rb = self._row(a), (self._row(b) if b is not None else None); pos = lambda d, p: f"{SHORT[d]}, {p} урок"
        q("UPDATE schedule SET day=?, lesson=? WHERE id=?", (DAYS[adst[0]], adst[1], a))
        if b is not None: q("UPDATE schedule SET day=?, lesson=? WHERE id=?", (DAYS[bdst[0]], bdst[1], b))
        if ra: log_change(ra[0], ra[1], ra[2], f"Урок «{ra[3]}» перенесён: {short_day(ra[1])}, {ra[2]} урок → {pos(*adst)}")
        if rb: log_change(rb[0], rb[1], rb[2], f"Урок «{rb[3]}» перенесён: {short_day(rb[1])}, {rb[2]} урок → {pos(*bdst)}")
    def rows(self): return q("SELECT day,lesson,class_name,subject,cabinet,teacher FROM schedule")
    def snapshot(self): return q("SELECT id,day,lesson,class_name,subject,cabinet,teacher FROM schedule")
    def restore(self, snap):
        con = sqlite3.connect(DB); con.execute("DELETE FROM schedule")
        con.executemany("INSERT INTO schedule(id,day,lesson,class_name,subject,cabinet,teacher) VALUES(?,?,?,?,?,?,?)", snap); con.commit(); con.close()
        log_change("", "", 0, "Отменено последнее действие в таблице расписания")
    def update(self, rid, subj, tea, cab):
        old = self._row(rid); q("UPDATE schedule SET subject=?, teacher=?, cabinet=? WHERE id=?", (subj, tea, cab, rid))
        if old:
            parts = [f"{n}: {o or '—'} → {v or '—'}" for n, o, v in (("Предмет", old[3], subj), ("Учитель", old[4], tea), ("Кабинет", old[5], cab)) if S(o) != S(v)]
            if parts: log_change(old[0], old[1], old[2], "; ".join(parts))
    def add(self, cls, d, p, subj, tea, cab):
        q("INSERT INTO schedule(day,lesson,class_name,subject,cabinet,teacher) VALUES(?,?,?,?,?,?)", (DAYS[d], p, cls, subj, cab, tea))
        log_change(cls, DAYS[d], p, f"Добавлен урок: {subj}" + (f", {tea}" if tea else "") + (f", каб. {cab}" if cab else ""))
    def delete(self, rid):
        old = self._row(rid); q("DELETE FROM schedule WHERE id=?", (rid,))
        if old: log_change(old[0], old[1], old[2], f"Удалён урок: {old[3]}" + (f", {old[4]}" if old[4] else "") + (f", каб. {old[5]}" if old[5] else ""))

class MemSource:
    """Таблица работает с только что составленным расписанием (в памяти, до нажатия «Применить»)."""
    def __init__(self, rows):
        self.items = [dict(id=i, day=r[0], lesson=r[1], cls=r[2], subject=r[3], cabinet=r[4], teacher=r[5]) for i, r in enumerate(rows)]
    def load(self):
        return {(it["cls"], DAYS.index(it["day"]), it["lesson"]): dict(id=it["id"], subject=it["subject"] or "", cabinet=it["cabinet"] or "", teacher=it["teacher"] or "")
                for it in self.items if it["day"] in DAYS}
    def move(self, a, adst, b, bdst):
        for it in self.items:
            if it["id"] == a: it["day"], it["lesson"] = DAYS[adst[0]], adst[1]
            elif b is not None and it["id"] == b: it["day"], it["lesson"] = DAYS[bdst[0]], bdst[1]
    def rows(self): return [(i["day"], i["lesson"], i["cls"], i["subject"], i["cabinet"], i["teacher"]) for i in self.items]
    def snapshot(self): return [dict(i) for i in self.items]
    def restore(self, snap): self.items = [dict(i) for i in snap]
    def update(self, rid, subj, tea, cab):
        for i in self.items:
            if i["id"] == rid: i["subject"], i["teacher"], i["cabinet"] = subj, tea, cab
    def add(self, cls, d, p, subj, tea, cab):
        self.items.append(dict(id=max([i["id"] for i in self.items] + [0]) + 1, day=DAYS[d], lesson=p, cls=cls, subject=subj, cabinet=cab, teacher=tea))
    def delete(self, rid): self.items = [i for i in self.items if i["id"] != rid]

class Grid:
    """Таблица расписания: классы по горизонтали, день и урок по вертикали; уроки перетаскиваются мышью."""
    CW, CH, HW, HH = 150, 58, 64, 30
    PALETTE = ["#dbeafe", "#dcfce7", "#fef9c3", "#fce7f3", "#ede9fe", "#ffedd5", "#cffafe", "#e0e7ff", "#f1f5f9", "#fae8ff", "#ecfccb", "#fee2e2"]

    def __init__(self, parent, src, status=None):
        self.src, self.status, self.parent = src, status, parent
        box = tk.Frame(parent, bg="white"); box.pack(fill="both", expand=True, padx=14, pady=10)
        self.cv = tk.Canvas(box, bg="white", highlightthickness=0, height=150)
        xs = ttk.Scrollbar(box, orient="horizontal", command=self.cv.xview); ys = ttk.Scrollbar(box, command=self.cv.yview)
        xs.pack(side="bottom", fill="x"); ys.pack(side="right", fill="y"); self.cv.pack(side="left", fill="both", expand=True)
        self.cv.configure(xscrollcommand=lambda a, b: (xs.set(a, b), self.sync()), yscrollcommand=lambda a, b: (ys.set(a, b), self.sync()))
        self.cv.bind("<ButtonPress-1>", self.press); self.cv.bind("<B1-Motion>", self.motion); self.cv.bind("<ButtonRelease-1>", self.release)
        self.cv.bind("<MouseWheel>", lambda e: self.cv.yview_scroll(-1 * (e.delta // 120), "units"))
        self.cv.bind("<Shift-MouseWheel>", lambda e: self.cv.xview_scroll(-1 * (e.delta // 120), "units"))
        self.cv.bind("<Double-Button-1>", self.dbl)
        self.drag, self.ox, self.oy, self.sel = None, 0, 0, None
        self.undo_stack = []
        self.parent.winfo_toplevel().bind("<Control-Key>", self.on_ctrl, add="+")
        self.reload(); self.build()

    @staticmethod
    def short(name):
        if "/" in (name or ""): return " / ".join(Grid.short(x) for x in name.split("/"))
        p = (name or "").split()
        return " ".join([p[0]] + [x[0] + "." for x in p[1:3]]) if len(p) > 1 else (name or "")

    def on_ctrl(self, e):
        if (e.keycode == 90 or (e.keysym or "").lower() in ("z", "cyrillic_ya")) and self.cv.winfo_exists() and self.cv.winfo_ismapped(): self.undo()

    def push(self):
        self.undo_stack.append(self.src.snapshot()); del self.undo_stack[:-50]

    def undo(self):
        if not self.undo_stack: return messagebox.showinfo("Отмена", "Отменять нечего: в этой таблице нет сделанных действий.")
        self.src.restore(self.undo_stack.pop()); self.sel = None; self.reload(); self.build(); self.update_status()

    def reload(self):
        self.cells = self.src.load()
        self.classes = sorted({k[0] for k in self.cells} | EXTRA, key=lambda c: (G.grade(c) or 99, c))
        self.P = max([7] + [k[2] for k in self.cells]); self.D = 6 if any(k[1] == 5 for k in self.cells) else 5

    def xy(self, k): return self.HW + self.classes.index(k[0]) * self.CW, self.HH + (k[1] * self.P + k[2] - 1) * self.CH

    def at(self, x, y):
        col, row = int((x - self.HW) // self.CW), int((y - self.HH) // self.CH)
        if x < self.HW or y < self.HH or col >= len(self.classes) or row >= self.D * self.P: return None
        d, p = divmod(row, self.P); return (self.classes[col], d, p + 1)

    def build(self):
        cv = self.cv; cv.delete("all")
        if not self.cells:
            cv.create_text(20, 20, anchor="nw", fill="#6f7d97", font=("Segoe UI", 11), text="Расписания пока нет. Составьте его во вкладке «Создать расписание» или загрузите из Excel.")
            return self.update_status()
        n, P = len(self.classes), self.P
        cv.configure(scrollregion=(0, 0, self.HW + n * self.CW, self.HH + self.D * P * self.CH))
        for i, c in enumerate(self.classes):
            cv.create_rectangle(self.HW + i * self.CW, 0, self.HW + (i + 1) * self.CW, self.HH, fill=BLUE, outline="white", tags=("colhdr",))
            cv.create_text(self.HW + i * self.CW + self.CW // 2, self.HH // 2, text=c.upper(), fill="white", font=("Segoe UI", 10, "bold"), tags=("colhdr",))
        for d in range(self.D):
            for p in range(P):
                y = self.HH + (d * P + p) * self.CH
                cv.create_rectangle(0, y, self.HW, y + self.CH, fill="#e8f0fc" if d % 2 == 0 else "#d7e5fb", outline="white", tags=("rowhdr",))
                cv.create_text(self.HW // 2, y + self.CH // 2, text=f"{SHORT[d]} {p + 1}", font=("Segoe UI", 10, "bold"), fill=INK, tags=("rowhdr",))
        cv.create_rectangle(0, 0, self.HW, self.HH, fill=BLUE, outline="white", tags=("rowhdr", "colhdr"))
        self.ox = self.oy = 0; self.draw()

    def draw(self):
        cv, P = self.cv, self.P; cv.delete("cell"); bad = G.cell_conflicts(self.cells)
        for d in range(self.D):
            for c in self.classes:
                for p in range(1, P + 1):
                    x0, y0 = self.xy((c, d, p)); r = self.cells.get((c, d, p)); x1, y1 = x0 + self.CW, y0 + self.CH
                    if not r:
                        cv.create_rectangle(x0, y0, x1, y1, fill="#fafbfd", outline="#e3e8f0", tags=("cell",)); continue
                    key = G.canon(r["subject"]); sc = G.difficulty(key, G.grade(c) or 0); out, w = "#cfd8e8", 1
                    if (c, d, p) in bad: out, w = "#d93025", 3
                    elif sc >= G.HARD_FROM and not 2 <= p <= 4: out, w = "#f29900", 3
                    cv.create_rectangle(x0, y0, x1, y1, fill=self.PALETTE[sum(map(ord, key)) % len(self.PALETTE)], outline=out, width=w, tags=("cell",))
                    two = "/" in (r["subject"] or "")      # деление на группы: два предмета в одной клетке
                    cv.create_text(x0 + self.CW // 2, y0 + (15 if two else 18), text=r["subject"][:40 if two else 26], width=self.CW - 8, font=("Segoe UI", 8 if two else 9, "bold"), fill=INK, tags=("cell",))
                    cv.create_text(x0 + self.CW // 2, y0 + (43 if two else 40), text=((" / ".join(x.split()[0] for x in r["teacher"].split("/") if x.strip()) + " · " + r["cabinet"]) if two else (f"{self.short(r['teacher'])} · {r['cabinet']}" if r["teacher"] or r["cabinet"] else ""))[:44 if two else 30],
                                   width=self.CW - 8, font=("Segoe UI", 8), fill="#44536e", tags=("cell",))
            y = self.HH + d * P * self.CH
            cv.create_line(0, y, self.HW + len(self.classes) * self.CW, y, fill=BLUE, width=2, tags=("cell",))
        cv.tag_raise("rowhdr"); cv.tag_raise("colhdr"); self.select(self.sel if self.sel and self.sel[0] in self.classes else None); self.update_status()

    def sync(self):
        if not getattr(self, "cells", None): return
        x, y = self.cv.canvasx(0), self.cv.canvasy(0)
        self.cv.move("rowhdr", x - self.ox, 0); self.cv.move("colhdr", 0, y - self.oy); self.ox, self.oy = x, y

    def update_status(self):
        self.A = G.check_rows(self.src.rows(), self.P)
        if self.status is not None:
            A = self.A
            self.status.config(text=f"Конфликтов: {len(G.cell_conflicts(self.cells))}  ·  СанПиН: больше нормы {A['norm'][0]}, сложные не на 2–4 уроке {A['hard'][0]}, "
                                    f"окна {A['gap'][0]}, пик нагрузки не вт/ср {A['peak'][0]}")

    def report(self):
        w = tk.Toplevel(self.parent); w.title("Отчёт по СанПиН"); w.geometry("760x520")
        t = tk.Text(w, wrap="word", font=("Segoe UI", 10)); t.pack(fill="both", expand=True)
        t.insert("1.0", "\n".join(["ПРОВЕРКА РАСПИСАНИЯ", ""] + G.violation_lines(self.A)))

    def select(self, k):
        self.sel = k; self.cv.delete("sel")
        if k:
            x0, y0 = self.xy(k)
            self.cv.create_rectangle(x0 + 2, y0 + 2, x0 + self.CW - 2, y0 + self.CH - 2, outline=BLUE, width=3, tags=("sel",))
            self.cv.tag_raise("rowhdr"); self.cv.tag_raise("colhdr")

    def dbl(self, e):
        if e.x < self.HW or e.y < self.HH or not self.classes: return
        self.cv.delete("ghost", "hl"); self.drag = None
        k = self.at(self.cv.canvasx(e.x), self.cv.canvasy(e.y))
        if k: self.select(k); self.edit(k)

    def edit_selected(self):
        if not self.sel: return messagebox.showinfo("Таблица", "Сначала выберите клетку одним щелчком (или дважды щёлкните по ней).")
        self.edit(self.sel)

    def edit(self, k):
        cls, d, p = k; cur = self.cells.get(k); top = self.parent.winfo_toplevel(); o = known_options(self.src.rows())
        busy = lambda f: {n for kk, r in self.cells.items() if kk[0] != cls and kk[1:] == (d, p) for n in G.split_names(r[f])}
        bt, bc = busy("teacher"), busy("cabinet")
        w = tk.Toplevel(top); w.title(f"{cls.upper()} · {DAYS[d]} · {p} урок"); w.configure(bg="white"); w.transient(top); w.grab_set(); w.resizable(False, False)
        tk.Label(w, text=f"{cls.upper()} · {DAYS[d]} · {p} урок" + ("" if cur else " (новый урок)"), bg="white", fg=INK, font=("Segoe UI", 12, "bold")).pack(padx=22, pady=(16, 4))
        tk.Label(w, text="В списках сначала свободные в это время. Можно ввести своё значение.", bg="white", fg="#6f7d97").pack(padx=22)
        box = {}
        for key, lab, vals in (("subject", "Предмет", o["subjects"]),
                               ("teacher", "Учитель", [t for t in o["teachers"] if t.lower() not in bt] + [t for t in o["teachers"] if t.lower() in bt]),
                               ("cabinet", "Кабинет", [c for c in o["cabinets"] if c.lower() not in bc] + [c for c in o["cabinets"] if c.lower() in bc])):
            tk.Label(w, text=lab, bg="white").pack(anchor="w", padx=22, pady=(10, 0))
            cb = ttk.Combobox(w, values=vals, width=38); cb.set(cur[key] if cur else ""); cb.pack(padx=22); box[key] = cb
        def save():
            subj, tea, cab = (box[x].get().strip() for x in ("subject", "teacher", "cabinet"))
            if not subj: return messagebox.showerror("Ошибка", "Введите предмет.")
            msgs = G.slot_messages(self.cells, cls, d, p, tea, cab)
            if msgs and not messagebox.askyesno("Конфликт", "\n".join(msgs) + "\n\nВсё равно сохранить?"): return
            self.push()
            if cur: self.src.update(cur["id"], subj, tea, cab)
            else: self.src.add(cls, d, p, subj, tea, cab)
            w.destroy(); self.reload(); self.draw(); self.select(k)
        def delete():
            if messagebox.askyesno("Удалить", "Удалить этот урок из расписания?"): self.push(); self.src.delete(cur["id"]); w.destroy(); self.reload(); self.draw()
        f = tk.Frame(w, bg="white"); f.pack(pady=18)
        RButton(f, text="Сохранить", command=save, primary=True).pack(side="left", padx=4)
        if cur: RButton(f, text="Удалить урок", command=delete).pack(side="left", padx=4)
        RButton(f, text="Отмена", command=w.destroy).pack(side="left", padx=4)

    def press(self, e):
        if e.x < self.HW or e.y < self.HH or not self.cells: return
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y); k = self.at(x, y)
        if k is None: return
        self.select(k)
        if k not in self.cells: return
        self.drag, self.gx, self.gy = k, x, y; x0, y0 = self.xy(k)
        self.cv.create_rectangle(x0, y0, x0 + self.CW, y0 + self.CH, outline=BLUE, width=3, tags=("ghost",))
        self.cv.create_rectangle(x0, y0, x0 + self.CW, y0 + self.CH, fill="#bcd4fb", outline=BLUE, width=2, tags=("ghost", "gmove"))
        self.cv.create_text(x0 + self.CW // 2, y0 + self.CH // 2, text=self.cells[k]["subject"][:26], font=("Segoe UI", 9, "bold"), fill=INK, tags=("ghost", "gmove"))

    def motion(self, e):
        if not self.drag: return
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        self.cv.move("gmove", x - self.gx, y - self.gy); self.gx, self.gy = x, y
        self.cv.delete("hl"); k = self.at(x, y)
        if k and k != self.drag:
            x0, y0 = self.xy(k)
            self.cv.create_rectangle(x0, y0, x0 + self.CW, y0 + self.CH, outline="#1d8a4e" if k[0] == self.drag[0] else "#d93025", width=4, tags=("hl",))

    def release(self, e):
        if not self.drag: return
        src, self.drag = self.drag, None
        dst = self.at(self.cv.canvasx(e.x), self.cv.canvasy(e.y)); self.cv.delete("ghost", "hl")
        if not dst or dst == src: return self.select(src)
        if dst[0] != src[0]: return messagebox.showinfo("Таблица", "Урок можно переносить только внутри одного класса.")
        msgs = G.move_messages(self.cells, src, dst)
        if msgs and not messagebox.askyesno("Конфликт", "\n".join(sorted(set(msgs))) + "\n\nВсё равно переместить?"): return
        a, b = self.cells[src], self.cells.get(dst); self.push()
        self.src.move(a["id"], dst[1:], b["id"] if b else None, src[1:])
        self.sel = dst; self.reload(); self.draw()

SCHEMES = {"blue": ("#e8f0fc", "#0c5ac8"), "green": ("#e4f4ea", "#1d8a4e"), "purple": ("#f0e8fd", "#7e3fcf"), "orange": ("#fff0dc", "#d9780a")}
ICON = ("Segoe UI Symbol", 15, "bold")

def rounded(cv, x0, y0, x1, y1, r, **kw):
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return cv.create_polygon(pts, smooth=True, **kw)

class RButton(tk.Canvas):
    """Обычная скруглённая кнопка (замена ttk.Button). primary=True: синяя, для главного действия."""
    def __init__(self, parent, text="", command=None, state="normal", primary=False):
        f = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        try: bg = parent.cget("bg")
        except Exception: bg = "white"
        super().__init__(parent, width=f.measure(text) + 34, height=38, bg=bg, highlightthickness=0)
        self.f = f; self.text, self.cmd, self.state, self.primary, self.hover = text, command, state, primary, False
        self.bind("<Enter>", lambda e: self.set_hover(True)); self.bind("<Leave>", lambda e: self.set_hover(False))
        self.bind("<Button-1>", lambda e: self.cmd() if self.state == "normal" and self.cmd else None)
        self.draw()

    def set_hover(self, v): self.hover = v and self.state == "normal"; self.draw()

    def configure(self, cnf=None, **kw):
        if "state" in kw: self.state = kw.pop("state"); self.draw()
        if "text" in kw:
            self.text = kw.pop("text"); super().configure(width=self.f.measure(self.text) + 34); self.draw()
        if cnf or kw: return super().configure(cnf, **kw)
    config = configure

    def draw(self):
        self.delete("all"); off = self.state != "normal"
        if self.primary: fill, out, fg = ("#0a48a6" if self.hover else BLUE), BLUE, "white"
        else: fill, out, fg = ("#eef4ff" if self.hover else "white"), (BLUE if self.hover else "#d3ddee"), INK
        if off: fill, out, fg = "#f1f4f9", "#e3e8f0", "#9aa7bd"
        rounded(self, 1, 1, int(self["width"]) - 1, 37, 11, fill=fill, outline=out)
        self.create_text(int(self["width"]) // 2, 19, text=self.text, fill=fg, font=("Segoe UI", 10, "bold"))
        self.configure(cursor="hand2" if not off else "arrow")

class NavButton(tk.Canvas):
    """Пункт бокового меню: скруглённая плашка."""
    def __init__(self, parent, text, command):
        super().__init__(parent, height=38, bg=BLUE, highlightthickness=0, cursor="hand2")
        self.text, self.cmd, self.active, self.hover = text, command, False, False
        self.bind("<Configure>", lambda e: self.draw(e.width))
        self.bind("<Enter>", lambda e: self.set_hover(True)); self.bind("<Leave>", lambda e: self.set_hover(False))
        self.bind("<Button-1>", lambda e: self.cmd())

    def set_hover(self, v): self.hover = v; self.draw(self.winfo_width())
    def set_active(self, v): self.active = v; self.draw(self.winfo_width())

    def draw(self, w):
        self.delete("all"); h = int(self["height"])
        rounded(self, 1, 2, w - 1, h - 2, min(11, h // 3), fill="#5b95e6" if self.active else ("#3a7de0" if self.hover else "#2a6dd4"), outline="")
        self.create_text(16, h // 2, text=self.text, anchor="w", fill="white", font=("Segoe UI", 10 if h >= 34 else 9, "bold"))

class Segmented(tk.Canvas):
    """Переключатель из нескольких вариантов в скруглённой плашке; выбранный вариант синий."""
    def __init__(self, parent, items, var, command=None):
        f = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        try: bg = parent.cget("bg")
        except Exception: bg = "white"
        ws = [f.measure(t) + 30 for _, t in items]
        super().__init__(parent, width=sum(ws) + 8, height=40, bg=bg, highlightthickness=0, cursor="hand2")
        self.items, self.ws, self.var, self.cmd = items, ws, var, command
        self.bind("<Button-1>", self.click); self.draw()

    def draw(self):
        self.delete("all"); rounded(self, 1, 1, sum(self.ws) + 7, 39, 12, fill="#f1f4f9", outline="#d3ddee"); x = 4
        for (v, t), w in zip(self.items, self.ws):
            on = self.var.get() == v
            if on: rounded(self, x, 4, x + w, 36, 9, fill=BLUE, outline="")
            self.create_text(x + w // 2, 20, text=t, fill="white" if on else INK, font=("Segoe UI", 10, "bold")); x += w

    def click(self, e):
        x = 4
        for (v, _), w in zip(self.items, self.ws):
            if x <= e.x < x + w:
                self.var.set(v); self.draw()
                if self.cmd: self.cmd()
                return
            x += w

class RowButton(tk.Canvas):
    """Кнопка-строка: скруглённая рамка, цветная иконка слева, жирная подпись."""
    def __init__(self, parent, text, glyph, scheme, command):
        super().__init__(parent, height=56, bg="white", highlightthickness=0, cursor="hand2")
        self.text, self.glyph, self.scheme, self.cmd, self.hover = text, glyph, scheme, command, False
        self.bind("<Configure>", lambda e: self.draw(e.width))
        self.bind("<Enter>", lambda e: self.set_hover(True)); self.bind("<Leave>", lambda e: self.set_hover(False))
        self.bind("<Button-1>", lambda e: self.cmd())

    def set_hover(self, v): self.hover = v; self.draw(self.winfo_width())

    def draw(self, w):
        self.delete("all"); bg, fg = SCHEMES[self.scheme]
        rounded(self, 2, 2, w - 2, 54, 10, fill="#f4f8ff" if self.hover else "white", outline="#b9cff5" if self.hover else "#e3e8f0")
        rounded(self, 12, 10, 48, 46, 9, fill=bg, outline=bg)
        self.create_text(30, 28, text=self.glyph, fill=fg, font=ICON)
        self.create_text(62, 28, text=self.text, anchor="w", fill=INK, font=("Segoe UI", 10, "bold"))

class Card(tk.Canvas):
    """Карточка раздела: иконка и заголовок сверху, под ними кнопки-строки."""
    def __init__(self, parent, title, glyph, scheme, items, on_click):
        super().__init__(parent, bg=BG, highlightthickness=0, height=200)
        self.inner = tk.Frame(self, bg="white"); self.win = self.create_window(18, 18, anchor="nw", window=self.inner)
        head = tk.Frame(self.inner, bg="white"); head.pack(fill="x", pady=(0, 12))
        tk.Label(head, text=title, bg="white", fg=INK, font=("Segoe UI", 13, "bold")).pack(side="left")
        for text, g, key in items: RowButton(self.inner, text, g, scheme, lambda k=key: on_click(k)).pack(fill="x", pady=3)
        self.inner.bind("<Configure>", lambda e: self.configure(height=e.height + 36))
        self.bind("<Configure>", self.draw)

    def draw(self, e):
        self.delete("bg"); rounded(self, 1, 1, e.width - 1, e.height - 1, 16, fill="white", outline="#e3e8f0", tags=("bg",))
        self.tag_lower("bg"); self.itemconfigure(self.win, width=e.width - 36)

HOME = [("Расписание", "☰", "blue", [("Расписание на день и неделю", "☰", "sched"), ("Таблица расписания", "▦", "grid"), ("По учителям и кабинетам", "▤", "views")]),
        ("Замены и изменения", "↔", "green", [("Изменить расписание на день", "✎", "edit"), ("Помощник замен", "⇄", "subs"), ("Просмотр изменений", "☷", "changes")]),
        ("Составление расписания", "✚", "purple", [("Создать расписание", "★", "create")]),
        ("Доступ", "☺", "blue", [("Пользователи", "☺", "users")]),
        ("Данные", "↑", "orange", [("Загрузить расписание из Excel", "↑", "upload"), ("Расписание звонков", "♪", "bells"), ("Резервные копии", "↺", "backups")])]

# ---------- учётные записи и вход ----------
ROLES = {"admin": "Администратор", "teacher": "Учитель", "student": "Ученик"}
ALLOWED = {"admin": None, "teacher": {"home", "sched", "grid", "edit", "create", "changes", "upload", "bells", "views", "subs"},
           "student": {"home", "sched", "changes"}}   # None = всё; «Пользователи» только у администратора
PW_ITER, MAX_FAILS, LOCK_SECONDS = 200_000, 5, 300

def auth_init():
    q("""CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, login TEXT UNIQUE, name TEXT, role TEXT, cls TEXT DEFAULT '',
         salt TEXT, pw TEXT, must_change INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, locked_until REAL DEFAULT 0)""")

def auth_init_log():
    q("""CREATE TABLE IF NOT EXISTS change_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, who TEXT, cls TEXT, day TEXT, lesson INTEGER, text TEXT)""")

CURRENT = {"name": ""}   # кто сейчас работает в программе (для журнала)

def log_change(cls, day, lesson, text):
    """Запись в журнал правок основного расписания; хранятся последние 500."""
    q("INSERT INTO change_log(ts,who,cls,day,lesson,text) VALUES(?,?,?,?,?,?)",
      (datetime.now().strftime("%Y-%m-%d %H:%M"), CURRENT["name"], S(cls).lower(), day or "", lesson or 0, text))
    q("DELETE FROM change_log WHERE id NOT IN (SELECT id FROM change_log ORDER BY id DESC LIMIT 500)")

def journal_rows(student_cls=None):
    rows = q("SELECT ts,who,cls,day,lesson,text FROM change_log ORDER BY id DESC LIMIT 300")
    return [r for r in rows if student_cls is None or r[2] in ("", S(student_cls).lower())]

def accounts_exist(): return bool(q("SELECT 1 FROM accounts LIMIT 1"))

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt, hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), PW_ITER).hex()

def check_pw(pw, salt, h): return hmac.compare_digest(hash_pw(pw, salt)[1], h)

def pw_problem(pw, login=""):
    if len(pw) < 8: return "Пароль должен быть не короче 8 символов"
    if pw.lower() == login.strip().lower(): return "Пароль не должен совпадать с логином"
    if not (any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw)): return "В пароле должны быть и буквы, и цифры"
    return None

def gen_pw():
    chars = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        p = "".join(secrets.choice(chars) for _ in range(8))
        if not pw_problem(p): return p

def add_account(login, name, role, cls, pw, must_change=True):
    login = login.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,32}", login): raise ValueError("Логин: 3–32 символа, латинские буквы, цифры, точка, дефис, подчёркивание")
    if not name.strip(): raise ValueError("Введите ФИО")
    if role not in ROLES: raise ValueError("Выберите роль: Администратор, Учитель или Ученик")
    if role == "student" and not cls.strip(): raise ValueError("Для ученика укажите класс")
    bad = pw_problem(pw, login)
    if bad: raise ValueError(bad)
    salt, h = hash_pw(pw)
    try: q("INSERT INTO accounts(login,name,role,cls,salt,pw,must_change) VALUES(?,?,?,?,?,?,?)",
           (login, name.strip(), role, cls.strip().lower(), salt, h, int(must_change)))
    except sqlite3.IntegrityError: raise ValueError("Такой логин уже есть")

_TR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", ["a","b","v","g","d","e","e","zh","z","i","y","k","l","m","n","o","p","r","s","t","u","f","kh","ts","ch","sh","sch","","y","","e","yu","ya"]))

def translit(t): return "".join(_TR.get(c, c) for c in t.lower())

def make_login(name, taken):
    """ivanov.i из «Иванов Иван Петрович»; при совпадении добавляется номер."""
    p = [x for x in re.split(r"\s+", name.strip()) if x]
    base = translit(p[0]) + ("." + translit(p[1])[:1] if len(p) > 1 else "")
    base = re.sub(r"[^a-z0-9._-]", "", base) or "user"
    base = base.ljust(3, "0")[:28]; lg, i = base, 1
    while lg in taken: i += 1; lg = f"{base}{i}"
    return lg

def parse_people(rows, default_role):
    """Строки Excel/CSV: ФИО, Класс, [Роль] -> список (ФИО, роль, класс); шапка необязательна."""
    out, role_of = [], {v.lower(): k for k, v in ROLES.items()}
    for r in rows:
        r = [S(c) for c in r] + ["", "", ""]
        if not r[0] or r[0].lower() in ("фио", "фамилия имя отчество"): continue
        role = role_of.get(r[2].lower()) or default_role
        out.append((r[0], role, r[1] if role == "student" else ""))
    return out

def bulk_create(people):
    """Создаёт учётные записи. Возвращает (список (ФИО, роль, класс, логин, пароль), список ошибок)."""
    taken = {r[0] for r in q("SELECT login FROM accounts")}; done, errs = [], []
    for name, role, cls in people:
        lg, pw = make_login(name, taken), gen_pw()
        try: add_account(lg, name, role, cls, pw, True)
        except ValueError as e: errs.append(f"{name}: {e}"); continue
        taken.add(lg); done.append((name, role, cls, lg, pw))
    return done, errs

def set_password(uid, pw, must_change):
    salt, h = hash_pw(pw)
    q("UPDATE accounts SET salt=?, pw=?, must_change=?, failed=0, locked_until=0 WHERE id=?", (salt, h, int(must_change), uid))

def login_user(login, pw):
    """Возвращает (пользователь, None) или (None, текст ошибки)."""
    bad = "Неверный логин или пароль"
    rows = q("SELECT id,login,name,role,cls,salt,pw,must_change,blocked,failed,locked_until FROM accounts WHERE login=?", (login.strip().lower(),))
    if not rows: hash_pw(pw); return None, bad                    # время ответа не выдаёт, есть ли такой логин
    uid, lg, name, role, cls, salt, h, mc, blocked, failed, until = rows[0]
    if blocked: return None, "Учётная запись заблокирована. Обратитесь к администратору."
    if until > time.time(): return None, f"Слишком много неудачных попыток. Подождите {int((until - time.time()) // 60) + 1} мин."
    if not check_pw(pw, salt, h):
        failed += 1
        q("UPDATE accounts SET failed=?, locked_until=? WHERE id=?", (0 if failed >= MAX_FAILS else failed, time.time() + LOCK_SECONDS if failed >= MAX_FAILS else 0, uid))
        return None, bad
    q("UPDATE accounts SET failed=0, locked_until=0 WHERE id=?", (uid,))
    return dict(id=uid, login=lg, name=name, role=role, cls=cls or "", must_change=bool(mc)), None

class LoginView(tk.Frame):
    """Окно входа. Если учётных записей ещё нет, предлагает создать администратора."""
    def __init__(self, parent, on_ok):
        super().__init__(parent, bg=BG); self.on_ok, self.first = on_ok, not accounts_exist()
        card = tk.Frame(self, bg="white", highlightbackground="#e3e8f0", highlightthickness=1); card.place(relx=0.5, rely=0.5, anchor="center")
        pad = tk.Frame(card, bg="white"); pad.pack(padx=44, pady=34)
        tk.Label(pad, text="Расписание", bg="white", fg=BLUE, font=("Segoe UI", 22, "bold")).pack()
        tk.Label(pad, text="Первый запуск: создайте учётную запись администратора" if self.first else "Вход в систему", bg="white", fg=INK,
                 font=("Segoe UI", 11, "bold"), wraplength=320).pack(pady=(4, 18))
        self.v = {}
        fields = ([("name", "ФИО", False)] if self.first else []) + [("login", "Логин", False), ("pw", "Пароль", True)] + ([("pw2", "Повторите пароль", True)] if self.first else [])
        for key, lab, secret in fields:
            tk.Label(pad, text=lab, bg="white", fg="#6f7d97", anchor="w").pack(fill="x")
            e = tk.Entry(pad, width=34, show="•" if secret else "", font=("Segoe UI", 11), relief="flat", highlightthickness=1,
                         highlightbackground="#d3ddee", highlightcolor=BLUE)
            e.pack(fill="x", ipady=6, pady=(2, 10)); e.bind("<Return>", lambda ev: self.submit()); self.v[key] = e
        self.err = tk.Label(pad, text="", bg="white", fg="#c0392b", wraplength=320, justify="left"); self.err.pack(fill="x")
        RButton(pad, text="Создать и войти" if self.first else "Войти", command=self.submit, primary=True).pack(pady=(8, 10))
        if not self.first:
            tk.Label(pad, text="Нет учётной записи или забыли пароль?\nОбратитесь к администратору школы.", bg="white", fg="#6f7d97", justify="center").pack()
        next(iter(self.v.values())).focus_set()

    def fail(self, text): self.err.config(text=text); self.v["pw"].delete(0, "end")

    def submit(self):
        g = {k: e.get() for k, e in self.v.items()}
        if self.first:
            if g["pw"] != g["pw2"]: return self.fail("Пароли не совпадают")
            try: add_account(g["login"], g["name"], "admin", "", g["pw"], False)
            except ValueError as e: return self.fail(str(e))
        u, err = login_user(g["login"], g["pw"])
        if err: return self.fail(err)
        self.on_ok(u)

# ---------- окно ----------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        init_db(); gen_init(); auth_init(); auth_init_log(); self.user = None
        try: backup_db("start")
        except Exception: pass
        self.title("Расписание"); self.configure(bg=BG)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight(); w, h = min(1280, int(sw * 0.94)), min(820, int(sh * 0.88))
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - 20)}"); self.minsize(min(1000, w), min(600, h)); self.nav_h = 0
        st = ttk.Style(self); st.theme_use("clam")
        st.configure("Treeview", rowheight=36, font=("Segoe UI", 10), borderwidth=0, background="white", fieldbackground="white", foreground=INK)
        st.map("Treeview", background=[("selected", "#dbe8ff")], foreground=[("selected", INK)])
        st.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"), background="#eef3fb", foreground=INK, relief="flat", padding=(10, 9),
                     borderwidth=0, bordercolor="#e3e8f0", lightcolor="#eef3fb", darkcolor="#eef3fb")
        st.map("Treeview.Heading", background=[("active", "#e1ebfa")])
        st.configure("TNotebook", background="white", borderwidth=0, tabmargins=(0, 0, 0, 0))
        st.configure("TNotebook.Tab", padding=(18, 9), font=("Segoe UI", 10, "bold"), background="#eef3fb", foreground=INK, borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", "white")], foreground=[("selected", BLUE)])
        st.configure("TCombobox", fieldbackground="white", background="white", bordercolor="#d3ddee", lightcolor="white", darkcolor="white", arrowcolor=BLUE, padding=7)
        st.map("TCombobox", fieldbackground=[("readonly", "white")], bordercolor=[("focus", BLUE)])
        st.configure("TScrollbar", background="#c9d6ea", troughcolor="#f1f4f9", bordercolor="#f1f4f9", lightcolor="#c9d6ea", darkcolor="#c9d6ea", arrowcolor=BLUE, relief="flat")
        st.configure("TButton", background="white", foreground=INK, bordercolor="#d3ddee", lightcolor="white", darkcolor="white",
                     focuscolor="white", padding=(14, 7), font=("Segoe UI", 10, "bold"))
        st.map("TButton", background=[("pressed", "#dce9ff"), ("active", "#eef4ff")], bordercolor=[("active", BLUE)]); st.configure("TRadiobutton", background="white")
        self.mode, self.cls, self.dayvar, self.edvar = tk.StringVar(value="week" if date.today().weekday() >= 5 else "today"), tk.StringVar(), tk.StringVar(), tk.StringVar()
        side = tk.Frame(self, bg=BLUE, width=230); side.pack(side="left", fill="y"); side.pack_propagate(False)
        tk.Label(side, text="Расписание", bg=BLUE, fg="white", font=("Segoe UI", 17, "bold")).pack(anchor="w", padx=18, pady=(20, 0))
        tk.Label(side, text="Школа", bg=BLUE, fg="#8fd3ff", font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(0, 18))
        self.nav = {}
        for key, text in (("home", "Главная"), ("sched", "Расписание"), ("grid", "Таблица расписания"), ("views", "По учителям и кабинетам"), ("edit", "Изменить расписание"), ("subs", "Помощник замен"), ("create", "Создать расписание"), ("changes", "Просмотр изменений"),
                          ("upload", "Загрузить расписание"), ("bells", "Расписание звонков"), ("backups", "Резервные копии"), ("users", "Пользователи")):
            b = NavButton(side, text, lambda k=key: self.show(k))
            self.nav[key] = b
        bot = tk.Frame(side, bg=BLUE); bot.pack(side="bottom", fill="x", padx=8, pady=(2, 10))
        NavButton(bot, "Пароль", self.change_own_password).pack(side="left", fill="x", expand=True, padx=2)
        NavButton(bot, "Выйти", self.logout).pack(side="left", fill="x", expand=True, padx=2)
        self.who = tk.Label(side, bg=BLUE, fg="#cfe3ff", font=("Segoe UI", 9), anchor="w", justify="left", wraplength=200)
        self.who.pack(side="bottom", fill="x", padx=18, pady=6)
        right = tk.Frame(self, bg=BG); right.pack(side="left", fill="both", expand=True, padx=16, pady=14)
        self.body = tk.Frame(right, bg="white", highlightbackground="#e3e8f0", highlightthickness=1)
        self.body.pack(fill="both", expand=True)
        self.bind("<Configure>", self.fit_nav); self.start_login()

    def report_callback_exception(self, exc, val, tb):
        import traceback
        msg = "".join(traceback.format_exception(exc, val, tb))
        try: open(os.path.join(APP, "error.log"), "a", encoding="utf-8").write(msg + "\n")
        except OSError: pass
        messagebox.showerror("Ошибка в программе", msg[-1500:])

    def fit_nav(self, e=None):
        """Пункты бокового меню сжимаются, если окно невысокое."""
        if e is not None and e.widget is not self: return
        h = self.winfo_height(); n = max(1, len(self.nav))
        per = max(28, min(38, (h - 190) // n - 2))
        if per != self.nav_h:
            self.nav_h = per
            for b in self.nav.values(): b.configure(height=per)

    def allowed(self, key):
        a = ALLOWED[self.user["role"]]; return a is None or key in a

    def start_login(self):
        self.user = None
        for k, b in self.nav.items(): b.pack_forget()
        self.lv = LoginView(self, self.after_login); self.lv.place(x=0, y=0, relwidth=1, relheight=1)

    def after_login(self, u):
        if u["must_change"] and not self.force_change(u): return
        self.user = u; CURRENT["name"] = u["name"]; self.lv.destroy()
        for k, b in self.nav.items():
            if self.allowed(k): b.pack(fill="x", padx=10, pady=2)
        self.who.config(text=f"{u['name']}\n{ROLES[u['role']]}" + (f" · {u['cls'].upper()}" if u["role"] == "student" else ""))
        self.show("home")

    def logout(self):
        CURRENT["name"] = ""
        for w in self.body.winfo_children(): w.destroy()
        self.start_login()

    def force_change(self, u):
        while True:
            v = self.form("Задайте свой пароль", [("Новый пароль", "", None, 1), ("Повторите пароль", "", None, 1)])
            if not v: return False
            bad = ("Пароли не совпадают" if v[0] != v[1] else pw_problem(v[0], u["login"])
                   or ("Новый пароль должен отличаться от временного" if check_pw(v[0], *q("SELECT salt,pw FROM accounts WHERE id=?", (u["id"],))[0]) else None))
            if bad: messagebox.showerror("Ошибка", bad); continue
            set_password(u["id"], v[0], False); return True

    def change_own_password(self):
        v = self.form("Смена пароля", [("Текущий пароль", "", None, 1), ("Новый пароль", "", None, 1), ("Повторите новый пароль", "", None, 1)])
        if not v: return
        if not check_pw(v[0], *q("SELECT salt,pw FROM accounts WHERE id=?", (self.user["id"],))[0]): return messagebox.showerror("Ошибка", "Текущий пароль неверный")
        bad = "Новые пароли не совпадают" if v[1] != v[2] else pw_problem(v[1], self.user["login"])
        if bad: return messagebox.showerror("Ошибка", bad)
        set_password(self.user["id"], v[1], False); messagebox.showinfo("Готово", "Пароль изменён.")

    def show(self, key):
        if self.user is None or not self.allowed(key): return
        for k, b in self.nav.items(): b.set_active(k == key)
        for w in self.body.winfo_children(): w.destroy()
        self.key = key; getattr(self, "page_" + key)()

    def bar(self, parent=None):
        f = tk.Frame(parent or self.body, bg="white"); f.pack(fill="x", padx=14, pady=10); return f

    def class_box(self, bar, cmd):
        cl = [self.user["cls"]] if self.user["role"] == "student" else classes()
        if self.cls.get() not in cl: self.cls.set(cl[0] if cl else "")
        label = lambda: f"Класс: {self.cls.get().upper()}  ▾"
        btn = RButton(bar, text=label()); btn.pack(side="left", padx=(14, 0))
        menu = tk.Menu(btn, tearoff=0, font=("Segoe UI", 11))
        def choose(c): self.cls.set(c); btn.configure(text=label()); cmd()
        for i, c in enumerate(cl): menu.add_command(label=c.upper(), columnbreak=bool(i and i % 10 == 0), command=lambda c=c: choose(c))
        def popup():
            try: menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
            finally: menu.grab_release()
        btn.cmd = popup if self.user["role"] != "student" else (lambda: None)

    def tree(self, cols, heads, widths, parent=None):
        f = tk.Frame(parent or self.body, bg="white"); f.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        t = ttk.Treeview(f, columns=cols, height=5, show="headings" if heads[0] else "tree headings")
        for c, h, w in zip(cols, heads, widths): t.heading(c, text=h); t.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(f, command=t.yview); t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        t.tag_configure("day", background="#e8f0fc", font=("Segoe UI", 10, "bold"))
        t.tag_configure("chg", background="#fff4d6"); t.tag_configure("blocked", background="#fdeceb", foreground="#c0392b"); return t

    def fill(self, t, days):
        b = bells(); cls = self.cls.get()
        for d in days:
            rows = [r for r in effective(d) if r["cls"].lower() == cls.lower()]
            mark = " (изменено)" if any(r["changed"] for r in rows) else ""
            t.insert("", "end", iid=f"h{d}", text="", values=(f"{DAYS[d.weekday()].upper()}{mark} – {d:%d.%m.%Y}", "", "", ""), tags=("day",))
            if not rows: t.insert("", "end", values=("", "Нет уроков", "", ""))
            for r in rows:
                tm = b.get(str(r["lesson"]), "").replace(" ", "").replace("-", " – ") or f"{r['lesson']} урок"
                tea = r["teacher"] + (f"   (было: {r['old_t']})" if r["old_t"] else "")
                cab = r["cab"] + (f" (было {r['old_c']})" if r["old_c"] else "")
                t.insert("", "end", iid=f"{d.isoformat()}|{r['lesson']}",
                         values=(f"{r['lesson']}. {tm}", r["subject"] + (" (изменено)" if r["changed"] else ""), tea, cab),
                         tags=("chg",) if r["changed"] else ())

    def page_sched(self):
        bar = self.bar()
        Segmented(bar, (("today", "Сегодня"), ("tomorrow", "Завтра"), ("week", "Неделя")), self.mode, self.page_refresh).pack(side="left")
        self.class_box(bar, self.page_refresh)
        self.t = self.tree(("a", "b", "c", "d"), ("Время", "Предмет", "Учитель", "Каб."), (170, 260, 280, 120))
        self.empty = tk.Label(self.body, bg="white", fg="#6f7d97", font=("Segoe UI", 15, "bold"))
        self.page_refresh()

    def page_refresh(self):
        for i in self.t.get_children(): self.t.delete(i)
        w, wk, m = date.today().weekday(), week_dates(), self.mode.get()
        if m == "today": days = [wk[w]] if w < len(wk) else []
        elif m == "tomorrow": days = [wk[w + 1]] if w + 1 < len(wk) else []
        else: days = wk
        if days:
            self.empty.pack_forget(); self.t.master.pack(fill="both", expand=True, padx=14, pady=(0, 14)); self.fill(self.t, days)
        else:
            self.t.master.pack_forget(); self.empty.config(text="Сегодня выходной" if m == "today" else "Завтра выходной"); self.empty.pack(pady=70)

    def page_edit(self):
        bar = self.bar(); wk = week_dates()
        self.class_box(bar, self.edit_refresh)
        vals = [f"{DAYS[i]} {d:%d.%m}" for i, d in enumerate(wk)]
        if self.dayvar.get() not in vals: self.dayvar.set(vals[min(date.today().weekday(), len(vals) - 1)])
        Segmented(bar, [(v, f"{short_day(v.split()[0])} {v[-5:]}") for v in vals], self.dayvar, self.edit_refresh).pack(side="left", padx=(14, 0))
        RButton(bar, text="Изменить выбранный урок", command=self.edit_dialog).pack(side="right")
        tk.Label(self.body, text="Выберите урок и нажмите кнопку (или дважды щёлкните по нему). Замена действует только на этот день.",
                 bg="white", fg="#6f7d97").pack(anchor="w", padx=14)
        self.t = self.tree(("a", "b", "c", "d"), ("Время", "Предмет", "Учитель", "Каб."), (170, 260, 280, 120))
        self.t.bind("<Double-1>", lambda e: self.edit_dialog()); self.edit_refresh()

    def edit_day(self):
        names = [f"{DAYS[i]} {d:%d.%m}" for i, d in enumerate(week_dates())]
        return week_dates()[names.index(self.dayvar.get())]

    def edit_refresh(self):
        for i in self.t.get_children(): self.t.delete(i)
        self.fill(self.t, [self.edit_day()])

    def edit_dialog(self):
        sel = self.t.selection()
        if not sel or "|" not in sel[0]: return messagebox.showinfo("Изменить", "Выберите урок в списке.")
        ds, les = sel[0].split("|"); d, les, cls = date.fromisoformat(ds), int(les), self.cls.get()
        r = next(x for x in effective(d) if x["lesson"] == les and x["cls"].lower() == cls.lower())
        ft, fc = free(d, les, cls, r["old_t"] or r["teacher"])
        w = tk.Toplevel(self); w.title("Замена"); w.geometry("380x290"); w.configure(bg="white"); w.transient(self); w.grab_set()
        tk.Label(w, text=f"{cls.upper()}, {les} урок, {r['subject']}", bg="white", font=("Segoe UI", 11, "bold")).pack(pady=(14, 8))
        NO = "(без изменений)"; vt, vc = tk.StringVar(value=NO), tk.StringVar(value=NO)
        for lab, var, vals in (("Учитель", vt, ft), ("Кабинет", vc, fc)):
            tk.Label(w, text=lab, bg="white").pack(anchor="w", padx=20)
            ttk.Combobox(w, textvariable=var, values=[NO] + vals, state="readonly").pack(fill="x", padx=20, pady=(0, 8))
        def save():
            set_change(cls, d, les, None if vt.get() == NO else vt.get(), None if vc.get() == NO else vc.get())
            w.destroy(); self.edit_refresh()
        def undo(): del_change(cls, ds, les); w.destroy(); self.edit_refresh()
        f = tk.Frame(w, bg="white"); f.pack(pady=10)
        RButton(f, text="Сохранить", command=save).pack(side="left", padx=4)
        RButton(f, text="Отменить изменение", command=undo).pack(side="left", padx=4)

    def form(self, title, fields):
        """fields: [(подпись, значение, подсказки или None)] -> список введённых значений или None."""
        w = tk.Toplevel(self); w.title(title); w.configure(bg="white"); w.transient(self); w.grab_set(); w.resizable(False, False)
        vs = []
        sec = []
        for lab, val, opts, *hide in fields:
            tk.Label(w, text=lab, bg="white").pack(anchor="w", padx=20, pady=(10, 0))
            v = tk.StringVar(value=val); vs.append(v); sec.append(bool(hide))
            (ttk.Combobox(w, textvariable=v, values=opts, width=34) if opts is not None
             else ttk.Entry(w, textvariable=v, width=37, show="•" if hide else "")).pack(padx=20)
        res = []
        def ok(): res.append([v.get() if h else v.get().strip() for v, h in zip(vs, sec)]); w.destroy()
        f = tk.Frame(w, bg="white"); f.pack(pady=14)
        RButton(f, text="Сохранить", command=ok).pack(side="left", padx=4)
        RButton(f, text="Отмена", command=w.destroy).pack(side="left", padx=4)
        self.wait_window(w); return res[0] if res else None

    def bell_edit(self):
        sel = self.t.selection(); b = bells(); k = sel[0] if sel else ""
        v = self.form("Звонок", [("Номер урока", k, None), ("Время (например, 8:10 - 08:50)", b.get(k, ""), None)])
        if not v: return
        if not v[0].isdigit() or not re.fullmatch(r"\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}", v[1]):
            return messagebox.showerror("Ошибка", "Номер урока — число, время — в виде 8:10 - 08:50.")
        b[str(int(v[0]))] = v[1]; save_bells(b); self.show("bells")

    def bell_del(self):
        sel = self.t.selection()
        if sel and messagebox.askyesno("Удалить", f"Удалить {sel[0]} урок из расписания звонков?"):
            b = bells(); b.pop(sel[0], None); save_bells(b); self.show("bells")

    # ---------- вкладка «Создать расписание» ----------
    def page_create(self):
        nb = ttk.Notebook(self.body); nb.pack(fill="both", expand=True, padx=10, pady=10)
        d, b, g = (tk.Frame(nb, bg="white") for _ in range(3))
        nb.add(d, text="1. Данные"); nb.add(b, text="2. Звонки"); nb.add(g, text="3. Составить")
        top = tk.Frame(d, bg="white"); top.pack(fill="x", pady=8, padx=6)
        RButton(top, text="Загрузить данные из Excel", primary=True, command=self.data_import).pack(side="left")
        RButton(top, text="Скачать пример файла", command=self.data_template).pack(side="left", padx=6)
        tk.Label(top, text="или заполните таблицы вручную:", bg="white", fg="#6f7d97").pack(side="left", padx=8)
        inner = ttk.Notebook(d); inner.pack(fill="both", expand=True)
        for t, name in (("gen_teachers", "Учителя"), ("gen_rooms", "Кабинеты"), ("gen_plan", "Учебный план (часов в неделю)"),
                        ("gen_pairs", "Деление на группы"), ("gen_limits", "Лимит нагрузки")):
            inner.add(self.crud(inner, t), text=name)
        self.bells_tab(b); self.gen_tab(g)

    def crud(self, parent, table):
        cols, heads, widths = GEN[table]; f = tk.Frame(parent, bg="white")
        bar = tk.Frame(f, bg="white"); bar.pack(fill="x", pady=6)
        box = tk.Frame(f, bg="white"); box.pack(fill="both", expand=True)
        t = ttk.Treeview(box, columns=cols, show="headings")
        for c, h, w in zip(cols, heads, widths): t.heading(c, text=h); t.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(box, command=t.yview); t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        def refresh():
            for i in t.get_children(): t.delete(i)
            for r in q(f"SELECT id,{','.join(cols)} FROM {table} ORDER BY id"): t.insert("", "end", iid=str(r[0]), values=[x or "" for x in r[1:]])
        def edit(new):
            sel = t.selection()
            if not new and not sel: return messagebox.showinfo("Данные", "Выберите строку в таблице.")
            cur = [""] * len(cols) if new else [x or "" for x in q(f"SELECT {','.join(cols)} FROM {table} WHERE id=?", (int(sel[0]),))[0]]
            v = self.form("Запись", [(h, c, None) for h, c in zip(heads, cur)])
            if not v: return
            if new: q(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", v)
            else: q(f"UPDATE {table} SET {','.join(c + '=?' for c in cols)} WHERE id=?", v + [int(sel[0])])
            refresh()
        def delete():
            for i in t.selection(): q(f"DELETE FROM {table} WHERE id=?", (int(i),))
            refresh()
        RButton(bar, text="Добавить", command=lambda: edit(True)).pack(side="left")
        RButton(bar, text="Изменить", command=lambda: edit(False)).pack(side="left", padx=6)
        RButton(bar, text="Удалить", command=delete).pack(side="left")
        t.bind("<Double-1>", lambda e: edit(False)); refresh(); return f

    def data_template(self):
        p = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile="Пример_данных.xlsx")
        if p: shutil.copy(os.path.join(RES, "templates", "data.xlsx"), p)

    def data_import(self):
        p = filedialog.askopenfilename(filetypes=[("Excel", "*.xlsx")])
        if not p: return
        try: d = G.parse_excel(read_xlsx(p))
        except ValueError as e: return messagebox.showerror("Ошибка", str(e))
        if q("SELECT 1 FROM gen_teachers LIMIT 1") and not messagebox.askyesno("Загрузка", "Данные в таблицах будут заменены. Продолжить?"): return
        gen_replace("gen_teachers", d["teachers"]); gen_replace("gen_rooms", d["rooms"])
        gen_replace("gen_plan", d["plan"]); gen_replace("gen_limits", d["limits"])
        messagebox.showinfo("Готово", f"Учителей: {len(d['teachers'])}\nКабинетов: {len(d['rooms'])}\n"
                                      f"Предметов в плане: {len(d['plan'])}\nЛимитов нагрузки: {len(d['limits'])}")
        self.show("create")

    def bells_tab(self, parent):
        bar = tk.Frame(parent, bg="white"); bar.pack(fill="x", pady=8, padx=6)
        box = tk.Frame(parent, bg="white"); box.pack(fill="both", expand=True, padx=6)
        t = ttk.Treeview(box, columns=("a", "b"), show="headings")
        for c, h, w in (("a", "Урок", 100), ("b", "Время", 220)): t.heading(c, text=h); t.column(c, width=w)
        t.pack(side="left", fill="both", expand=True)
        def refresh():
            for i in t.get_children(): t.delete(i)
            for k, v in sorted(bells().items(), key=lambda x: int(x[0])): t.insert("", "end", iid=k, values=(f"{k} урок", v.replace(" ", "")))
        def edit():
            sel = t.selection(); k = sel[0] if sel else str(len(bells()) + 1)
            v = self.form("Звонок", [("Номер урока", k, None), ("Время (например, 8:10 - 08:50)", bells().get(k, ""), None)])
            if not v: return
            if not v[0].isdigit() or not re.fullmatch(r"\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}", v[1]):
                return messagebox.showerror("Ошибка", "Номер урока — число, время — в виде 8:10 - 08:50.")
            b = bells(); b[str(int(v[0]))] = v[1]; save_bells(b); refresh()
        def delete():
            b = bells()
            for i in t.selection(): b.pop(i, None)
            save_bells(b); refresh()
        def auto():
            v = self.form("Автозаполнение звонков", [("Начало 1-го урока", "8:10", None), ("Длительность урока, мин", "40", None),
                                                     ("Перемена, мин", "10", None), ("Количество уроков", "7", None)])
            if not v: return
            try:
                h, m = map(int, v[0].split(":")); ln, br, n = int(v[1]), int(v[2]), int(v[3]); cur = h * 60 + m; b = {}
                for i in range(1, n + 1):
                    b[str(i)] = f"{cur // 60}:{cur % 60:02d} - {(cur + ln) // 60:02d}:{(cur + ln) % 60:02d}"; cur += ln + br
            except ValueError: return messagebox.showerror("Ошибка", "Проверьте значения: время в виде 8:10, остальное числа.")
            save_bells(b); refresh()
        RButton(bar, text="Добавить / изменить", command=edit).pack(side="left")
        RButton(bar, text="Удалить", command=delete).pack(side="left", padx=6)
        RButton(bar, text="Заполнить автоматически", command=auto).pack(side="left")
        t.bind("<Double-1>", lambda e: edit()); refresh()

    def gen_tab(self, parent):
        tk.Label(parent, justify="left", bg="white", fg="#6f7d97", text=(
            "Программа составит расписание из данных (учителя, кабинеты, учебный план) с учётом лимитов нагрузки,\n"
            "занятости учителей и кабинетов. Выберите 5 или 6 учебных дней (для шестидневки действуют свои нормы недельной нагрузки, СанПиН табл. 6.6). Результат откроется таблицей: её можно править перетаскиванием,\n"
            "а текущее расписание заменится, только когда вы нажмёте «Применить».")).pack(anchor="w", padx=10, pady=(10, 4))
        bar = tk.Frame(parent, bg="white"); bar.pack(fill="x", padx=10, pady=6)
        days = tk.StringVar(value="5 дней (Пн–Пт)")
        ttk.Combobox(bar, textvariable=days, state="readonly", width=16, values=["5 дней (Пн–Пт)", "6 дней (Пн–Сб)"]).pack(side="left", padx=(0, 8))
        mode = tk.StringVar(value="Обычно (30 попыток)")
        ttk.Combobox(bar, textvariable=mode, state="readonly", width=24, values=["Быстро (10 попыток)", "Обычно (30 попыток)", "Тщательно (100 попыток)"]).pack(side="left")
        st = tk.Label(bar, bg="white", fg="#6f7d97"); res = {}
        box = tk.Frame(parent, bg="white"); box.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        txt = tk.Text(box, wrap="word", font=("Segoe UI", 10), relief="flat", bg="#f9fbfe"); sb = ttk.Scrollbar(box, command=txt.yview)
        txt.configure(yscrollcommand=sb.set); txt.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        def run():
            M = G.build_data(q("SELECT name,subjects,classes FROM gen_teachers ORDER BY id"), q("SELECT name,subject FROM gen_rooms ORDER BY id"),
                             q("SELECT subject,g5,g6,g7,g8,g9,g10,g11 FROM gen_plan ORDER BY id"), q("SELECT grade,week FROM gen_limits"), 6 if days.get().startswith("6") else 5,
                             q("SELECT class_name,subjects FROM gen_pairs"))
            bl = [int(k) for k in bells()]; P = min(max(bl), 8) if bl else 7
            n = int(mode.get().split("(")[1].split()[0])
            def prog(i, tot, sc): st.config(text=f"Попытка {i} из {tot}: не размещено {sc[0]}"); self.update()
            try: r = G.generate(M, P, n, prog, 40, 6 if days.get().startswith("6") else 5)
            except ValueError as e: return messagebox.showerror("Ошибка", str(e))
            res.clear(); res.update(r); st.config(text="Готово")
            skipped = [l.strip() for l in r["text"].split("\n") if "пара пропущена" in l]
            if skipped: messagebox.showwarning("Деление на группы", "Часть пар не учтена:\n\n" + "\n".join(skipped) + "\n\nИсправьте названия во вкладке «Деление на группы» (они должны совпадать с учебным планом) и составьте расписание заново.")
            txt.delete("1.0", "end"); txt.insert("1.0", r["text"])
            res["src"] = MemSource(r["rows"]); sh.config(state="normal"); self.preview(res)
        RButton(bar, text="Составить расписание", primary=True, command=run).pack(side="left", padx=8)
        sh = RButton(bar, text="Показать таблицу", command=lambda: self.preview(res), state="disabled"); sh.pack(side="left")
        st.pack(side="left", padx=10)

    # ---------- таблица расписания ----------
    def page_grid(self):
        bar = self.bar()
        st = tk.Label(bar, bg="white", fg="#6f7d97")
        RButton(bar, text="Изменить клетку", command=lambda: self.grid.edit_selected(), primary=True).pack(side="left")
        RButton(bar, text="Отменить (Ctrl+Z)", command=lambda: self.grid.undo()).pack(side="left", padx=(6, 0))
        RButton(bar, text="Скачать Excel", command=lambda: self.export_excel()).pack(side="left", padx=6)
        RButton(bar, text="Отчёт по СанПиН", command=lambda: self.grid.report()).pack(side="left")
        RButton(bar, text="Новый класс", command=self.grid_new_class).pack(side="left", padx=6)
        RButton(bar, text="Удалить класс", command=self.grid_del_class).pack(side="left")
        st.pack(side="left", padx=10)
        tk.Label(self.body, bg="white", fg="#6f7d97", justify="left", wraplength=780, text=self.GRID_HINT).pack(anchor="w", padx=14)
        self.grid = Grid(self.body, DBSource(), st)

    def grid_new_class(self):
        v = self.form("Новый класс", [("Название класса (например, 9а)", "", None)])
        if v and v[0]: EXTRA.add(v[0].lower()); self.grid.reload(); self.grid.build()

    def grid_del_class(self):
        k = self.grid.sel
        if not k: return messagebox.showinfo("Таблица", "Выберите любую клетку нужного класса, потом нажмите «Удалить класс».")
        if messagebox.askyesno("Удалить класс", f"Удалить класс {k[0].upper()} и всё его расписание?"):
            q("DELETE FROM schedule WHERE class_name=?", (k[0],)); log_change(k[0], "", 0, "Класс удалён вместе с расписанием"); EXTRA.discard(k[0]); self.grid.sel = None; self.grid.reload(); self.grid.build()

    GRID_HINT = ("Щёлкните по клетке, чтобы выбрать её. Двойной щелчок (или кнопка «Изменить клетку»): поменять предмет, учителя, кабинет; на пустой клетке добавить урок. "
                 "Чтобы перенести урок, перетащите его на другую клетку того же класса, если клетка занята, уроки поменяются местами. "
                 "Красная рамка: конфликт (учитель или кабинет в двух местах), оранжевая: сложный предмет не на 2–4 уроке.")

    def export_excel(self, rows=None):
        p = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile="Расписание.xlsx", filetypes=[("Excel", "*.xlsx")])
        if not p: return
        try: export_schedule_xlsx(p, rows)
        except ImportError: return messagebox.showerror("Ошибка", "Установите openpyxl: pip install openpyxl")
        except (ValueError, OSError) as e: return messagebox.showerror("Ошибка", str(e))
        messagebox.showinfo("Готово", "Расписание сохранено в Excel.")

    def apply_schedule(self, rows, window=None):
        if not messagebox.askyesno("Применить", "Текущее расписание будет заменено новым. Замены на отдельные дни сохранятся. Продолжить?"): return
        backup_db("before_apply")
        con = sqlite3.connect(DB); con.execute("DELETE FROM schedule")
        con.executemany("INSERT INTO schedule(day,lesson,class_name,subject,cabinet,teacher) VALUES(?,?,?,?,?,?)", rows)
        con.commit(); con.close(); EXTRA.clear(); log_change("", "", 0, "Расписание заменено составленным программой")
        if window: window.destroy()
        messagebox.showinfo("Готово", "Расписание сохранено. Его можно править перетаскиванием в разделе «Таблица расписания»."); self.show("grid")

    def preview(self, res):
        w = tk.Toplevel(self); w.title("Составленное расписание (ещё не сохранено)"); w.geometry(f"{min(1220, int(self.winfo_width() * 0.96))}x{min(740, int(self.winfo_height() * 0.96))}+30+30"); w.configure(bg="white")
        bar = tk.Frame(w, bg="white"); bar.pack(fill="x", padx=14, pady=(12, 0)); st = tk.Label(bar, bg="white", fg="#6f7d97")
        RButton(bar, text="Применить как текущее расписание", primary=True, command=lambda: self.apply_schedule(res["src"].rows(), w)).pack(side="left")
        RButton(bar, text="Изменить клетку", command=lambda: g.edit_selected()).pack(side="left", padx=6)
        RButton(bar, text="Отменить (Ctrl+Z)", command=lambda: g.undo()).pack(side="left")
        RButton(bar, text="Скачать Excel", command=lambda: self.export_excel(res["src"].rows())).pack(side="left", padx=6)
        RButton(bar, text="Отчёт по СанПиН", command=lambda: g.report()).pack(side="left")
        st.pack(side="left", padx=10)
        tk.Label(w, bg="white", fg="#6f7d97", justify="left", wraplength=1100, anchor="w",
                 text="Это предпросмотр: расписание в базу ещё не записано. Правьте его перетаскиванием, затем нажмите «Применить». " + self.GRID_HINT).pack(anchor="w", padx=14, pady=4)
        g = Grid(w, res["src"], st)

    def page_home(self):
        cvs = tk.Canvas(self.body, bg=BG, highlightthickness=0); sb = ttk.Scrollbar(self.body, command=cvs.yview)
        cvs.configure(yscrollcommand=sb.set); sb.pack(side="right", fill="y"); cvs.pack(side="left", fill="both", expand=True)
        f = tk.Frame(cvs, bg=BG); win = cvs.create_window(0, 0, anchor="nw", window=f)
        f.bind("<Configure>", lambda e: cvs.configure(scrollregion=cvs.bbox("all")))
        def wheel(e):
            if cvs.winfo_exists(): cvs.yview_scroll(-1 * (e.delta // 120), "units")
        self.bind_all("<MouseWheel>", wheel)
        tk.Label(f, text="Что будем делать?", bg=BG, fg=INK, font=("Segoe UI", 17, "bold")).pack(anchor="w", padx=20, pady=(18, 6))
        g = tk.Frame(f, bg=BG); g.pack(fill="x", padx=14); cards = []
        shown = [(t, gl, sc, [x for x in it if self.allowed(x[2])]) for t, gl, sc, it in HOME]
        for title, glyph, scheme, items in (x for x in shown if x[3]): cards.append(Card(g, title, glyph, scheme, items, self.show))
        def relayout(width):
            cols = 1 if width < 560 else 2 if width < 1150 else 3
            for c in range(3): g.columnconfigure(c, weight=1 if c < cols else 0, uniform="c" if c < cols else "")
            for i, c in enumerate(cards): c.grid(row=i // cols, column=i % cols, sticky="new", padx=6, pady=8)
        cvs.bind("<Configure>", lambda e: (cvs.itemconfigure(win, width=e.width), relayout(e.width)))

    UTABS = [("teacher", "Учителя"), ("student", "Ученики"), ("admin", "Администраторы")]

    def page_users(self):
        bar = self.bar()
        RButton(bar, text="Добавить", command=self.user_add, primary=True).pack(side="left")
        RButton(bar, text="Добавить списком", command=self.user_bulk).pack(side="left", padx=6)
        RButton(bar, text="Сбросить пароль", command=self.user_reset).pack(side="left")
        RButton(bar, text="Заблокировать / разблокировать", command=self.user_block).pack(side="left", padx=6)
        RButton(bar, text="Удалить", command=self.user_del).pack(side="left")
        self.unb = ttk.Notebook(self.body); self.unb.pack(fill="both", expand=True, padx=14, pady=(0, 14)); self.utrees = {}
        for role, title in self.UTABS:
            fr = tk.Frame(self.unb, bg="white"); self.unb.add(fr, text=title)
            self.utrees[role] = self.tree(("a", "b", "c", "d"), ("Логин", "ФИО", "Класс", "Состояние"), (150, 300, 90, 220), parent=fr)
        self.users_refresh()

    def users_refresh(self):
        for i, (role, title) in enumerate(self.UTABS):
            t = self.utrees[role]
            for x in t.get_children(): t.delete(x)
            rows = q("SELECT id,login,name,cls,must_change,blocked FROM accounts WHERE role=? ORDER BY blocked, cls, name", (role,))
            for uid, lg, name, cls, mc, bl in rows:      # заблокированные внизу и красным
                t.insert("", "end", iid=str(uid), values=(lg, name, (cls or "").upper(), "заблокирован" if bl else ("ждёт смены пароля" if mc else "активен")),
                         tags=("blocked",) if bl else ())
            self.unb.tab(i, text=f"{title} ({len(rows)})")

    def cur_role(self): return self.UTABS[self.unb.index(self.unb.select())][0]

    def sel_user(self):
        sel = self.utrees[self.cur_role()].selection()
        if not sel: messagebox.showinfo("Пользователи", "Выберите пользователя в списке."); return None
        return q("SELECT id,login,name,role FROM accounts WHERE id=?", (int(sel[0]),))[0]

    def show_pw(self, login, pw):
        messagebox.showinfo("Данные для входа", f"Логин: {login}\nВременный пароль: {pw}\n\nПередайте их пользователю. При первом входе он задаст свой пароль. "
                                                 "Этот пароль больше нигде не показывается (скопировать: Ctrl+C в этом окне).")

    def user_add(self):
        v = self.form("Новая учётная запись", [("ФИО", "", None), ("Логин (латиницей, например ivanov.i)", "", None), ("Роль", ROLES[self.cur_role()], list(ROLES.values())),
                                                ("Класс (только для ученика, например 5а)", "", None)])
        if not v: return
        role, pw = next((k for k, t in ROLES.items() if t.lower() == v[2].lower()), None), gen_pw()
        try: add_account(v[1], v[0], role, v[3], pw, True)
        except ValueError as e: return messagebox.showerror("Ошибка", str(e))
        self.users_refresh(); self.show_pw(v[1].strip().lower(), pw)

    def user_bulk(self):
        role = self.cur_role()
        if not messagebox.askyesno("Добавить списком", "Выберите Excel-файл (или CSV) со списком: столбцы «ФИО», «Класс» (для учеников), необязательно «Роль» "
                                   f"(Администратор / Учитель / Ученик). Если роль не указана, будет «{ROLES[role]}».\n\nЛогины и временные пароли создаются автоматически. Продолжить?"): return
        p = filedialog.askopenfilename(filetypes=[("Excel / CSV", "*.xlsx *.csv")])
        if not p: return
        try:
            if p.lower().endswith(".csv"):
                import csv
                with open(p, encoding="utf-8-sig", newline="") as f: rows = list(csv.reader(f, delimiter=";" if ";" in f.readline() else ","))
            else:
                from openpyxl import load_workbook
                rows = [list(r) for r in load_workbook(p, read_only=True, data_only=True).active.iter_rows(values_only=True)]
        except Exception as e: return messagebox.showerror("Ошибка", f"Не удалось прочитать файл: {e}")
        people = parse_people(rows, role)
        if not people: return messagebox.showinfo("Добавить списком", "В файле не нашлось ни одного ФИО.")
        done, errs = bulk_create(people); self.users_refresh()
        if done:
            sp = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile="Логины и пароли.xlsx", title="Сохранить список логинов и паролей (пароли больше нигде не показываются)", filetypes=[("Excel", "*.xlsx")])
            if sp:
                try:
                    from openpyxl import Workbook
                    wb = Workbook(); ws = wb.active; ws.title = "Логины"; ws.append(["ФИО", "Роль", "Класс", "Логин", "Временный пароль"])
                    for n, r, c, lg, pw in done: ws.append([n, ROLES[r], c.upper(), lg, pw])
                    for col, w in zip("ABCDE", (34, 16, 8, 22, 20)): ws.column_dimensions[col].width = w
                    wb.save(sp)
                except Exception as e: errs.append(f"Файл с паролями не сохранён: {e}")
        messagebox.showinfo("Готово", f"Создано учётных записей: {len(done)}" + (f"\nНе создано: {len(errs)}\n" + "\n".join(errs[:10]) if errs else "")
                            + "\n\nФайл с логинами и паролями выдайте пользователям; при первом входе они задают свой пароль.")

    def user_reset(self):
        u = self.sel_user()
        if u: pw = gen_pw(); set_password(u[0], pw, True); self.users_refresh(); self.show_pw(u[1], pw)

    def user_block(self):
        u = self.sel_user()
        if not u: return
        if u[0] == self.user["id"]: return messagebox.showinfo("Пользователи", "Нельзя заблокировать свою учётную запись.")
        q("UPDATE accounts SET blocked=1-blocked, failed=0, locked_until=0 WHERE id=?", (u[0],)); self.users_refresh()

    def user_del(self):
        u = self.sel_user()
        if not u: return
        if u[0] == self.user["id"]: return messagebox.showinfo("Пользователи", "Нельзя удалить свою учётную запись.")
        if messagebox.askyesno("Удалить", f"Удалить пользователя {u[2]} ({u[1]})?"): q("DELETE FROM accounts WHERE id=?", (u[0],)); self.users_refresh()

    # ---------- расписание по учителю / кабинету / классу ----------
    def picker(self, bar, names, var, cmd, prefix):
        if var.get() not in names: var.set(names[0] if names else "")
        label = lambda: f"{prefix}: {var.get()}  ▾"
        btn = RButton(bar, text=label()); btn.pack(side="left", padx=(14, 0))
        menu = tk.Menu(btn, tearoff=0, font=("Segoe UI", 11))
        def choose(n): var.set(n); btn.configure(text=label()); cmd()
        for i, n in enumerate(names): menu.add_command(label=n, columnbreak=bool(i and i % 12 == 0), command=lambda n=n: choose(n))
        def popup():
            try: menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
            finally: menu.grab_release()
        btn.cmd = popup

    def page_views(self):
        self.vrows = q("SELECT day,lesson,class_name,subject,cabinet,teacher FROM schedule")
        if not hasattr(self, "vmode"): self.vmode, self.vname = tk.StringVar(value="teacher"), tk.StringVar()
        mode = self.vmode.get(); bar = self.bar()
        Segmented(bar, (("class", "По классу"), ("teacher", "По учителю"), ("cabinet", "По кабинету")), self.vmode, self.views_switch).pack(side="left")
        if mode == "class": names = sorted({r[2] for r in self.vrows}, key=lambda c: (G.grade(c) or 99, c)); pre = "Класс"
        else:
            col = 5 if mode == "teacher" else 4; pre = "Учитель" if mode == "teacher" else "Кабинет"
            names = sorted({x.strip() for r in self.vrows for x in S(r[col]).split("/") if x.strip()}, key=str.lower)
        if self.user["role"] == "teacher" and mode == "teacher" and not self.vname.get():
            self.vname.set(next((n for n in names if n.lower() == S(self.user["name"]).lower()), ""))   # свой учитель выбирается сам
        self.picker(bar, names, self.vname, self.views_refresh, pre)
        RButton(bar, text="Печать / PDF", command=self.view_print, primary=True).pack(side="right")
        self.t = self.tree(("t",) + tuple("d%d" % i for i in range(ndays())), ("Урок",) + tuple(DAYS[:ndays()]), (140,) + (190 if ndays() == 5 else 160,) * ndays())
        self.views_refresh()

    def views_switch(self): self.vname.set(""); self.show("views")

    def views_refresh(self):
        for i in self.t.get_children(): self.t.delete(i)
        mode, name = self.vmode.get(), S(self.vname.get()).lower(); b = bells(); P = max([7] + [r[1] for r in self.vrows]); cell = {}
        for day, les, cls, subj, cab, tea in self.vrows:
            d = next((i for i, x in enumerate(DAYS) if x.lower() == S(day).lower()), None)
            if d is None: continue
            if mode == "class" and S(cls).lower() == name: txt = f"{subj} · {Grid.short(tea)} · {cab}".strip(" ·")
            elif mode == "teacher" and name in G.split_names(tea): txt = f"{S(cls).upper()} · {subj} · каб. {cab}"
            elif mode == "cabinet" and name in G.split_names(cab): txt = f"{S(cls).upper()} · {subj} · {Grid.short(tea)}"
            else: continue
            cell.setdefault((les, d), []).append(txt)
        self.vtable = []
        for les in range(1, P + 1):
            tm = b.get(str(les), "").replace(" ", "").replace("-", " – ")
            row = [f"{les}. {tm}".strip()] + [" / ".join(cell.get((les, d), [])) for d in range(ndays())]
            self.vtable.append(row)
            clash = mode != "class" and any(len(cell.get((les, d), [])) > 1 for d in range(ndays()))
            self.t.insert("", "end", values=row, tags=("blocked",) if clash else ())

    def view_print(self):
        mode = {"class": "Расписание класса", "teacher": "Расписание учителя", "cabinet": "Расписание кабинета"}[self.vmode.get()]
        page = ("<!doctype html><meta charset='utf-8'><title>Расписание</title><style>body{font-family:'Segoe UI',Arial,sans-serif;margin:24px}h1{font-size:20px}"
                "table{border-collapse:collapse;width:100%}td,th{border:1px solid #444;padding:6px 8px;font-size:13px;vertical-align:top}th{background:#e8f0fc}"
                "@page{size:landscape}</style>" f"<h1>{escape(mode)}: {escape(self.vname.get())}</h1><table><tr><th>Урок</th>"
                + "".join(f"<th>{d}</th>" for d in DAYS[:ndays()]) + "</tr>"
                + "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in self.vtable)
                + "</table><script>window.onload=function(){setTimeout(function(){window.print()},300)}</script>")
        p = os.path.join(tempfile.gettempdir(), "raspisanie_print.html")
        open(p, "w", encoding="utf-8").write(page); webbrowser.open(Path(p).as_uri())

    # ---------- помощник замен ----------
    def page_subs(self):
        if not hasattr(self, "sdate"): self.sdate, self.sname = tk.StringVar(), tk.StringVar()
        wk = week_dates(); vals = [(d.isoformat(), f"{SHORT[i]} {d:%d.%m}") for i, d in enumerate(wk)]
        if self.sdate.get() not in [v for v, _ in vals]: self.sdate.set(vals[min(date.today().weekday(), len(vals) - 1)][0])
        bar = self.bar(); Segmented(bar, vals, self.sdate, self.subs_refresh).pack(side="left")
        self.picker(bar, sorted(teacher_profile(), key=str.lower), self.sname, self.subs_refresh, "Отсутствует")
        RButton(bar, text="Назначить автоматически", command=self.subs_auto, primary=True).pack(side="right")
        tk.Label(self.body, bg="white", fg="#6f7d97", justify="left", wraplength=800, text=(
            "1. Выберите урок отсутствующего учителя.  2. Ниже выберите замену: сверху те, кто ведёт этот предмет (★).  3. Нажмите «Назначить». "
            "«Назначить автоматически» ставит свободных учителей того же предмета или класса на все уроки сразу.")).pack(anchor="w", padx=14)
        self.t = self.tree(("a", "b", "c", "d", "e"), ("Урок", "Класс", "Предмет", "Кабинет", "Замена"), (150, 80, 220, 100, 300)); self.t.configure(height=6)
        self.t.bind("<<TreeviewSelect>>", lambda e: self.subs_cands())
        b2 = self.bar(); RButton(b2, text="Назначить выбранного учителя", command=self.subs_assign, primary=True).pack(side="left")
        RButton(b2, text="Отменить замену на этом уроке", command=self.subs_undo).pack(side="left", padx=6)
        self.t2 = self.tree(("a", "b", "c"), ("Свободный учитель", "Почему подходит", "Уроков в этот день"), (330, 220, 160)); self.t2.configure(height=6)
        self.subs_refresh()

    def subs_refresh(self, keep=None):
        for t in (self.t, self.t2):
            for i in t.get_children(): t.delete(i)
        d = date.fromisoformat(self.sdate.get()); absent = S(self.sname.get()).lower(); self.slist = {}; b = bells()
        ch = {(r[0].lower(), r[1]): r[2] for r in q("SELECT class_name,lesson,teacher FROM schedule_changes WHERE valid_date=?", (d.isoformat(),))}
        for les, cls, subj, cab, tea in q("SELECT lesson,class_name,subject,cabinet,teacher FROM schedule WHERE LOWER(day)=LOWER(?) ORDER BY lesson", (DAYS[d.weekday()],)):
            if S(tea).lower() != absent: continue
            new = ch.get((cls.lower(), les)); iid = f"{cls}|{les}"; self.slist[iid] = (cls, les, subj)
            tm = b.get(str(les), "").replace(" ", "").replace("-", " – ")
            self.t.insert("", "end", iid=iid, values=(f"{les}. {tm}".strip(), cls.upper(), subj, cab or "", f"заменит: {new}" if new else "не заменён"), tags=("chg",) if new else ())
        if not self.slist: self.t.insert("", "end", values=("", "", "В этот день у учителя нет уроков", "", ""))
        elif keep in self.slist: self.t.selection_set(keep)

    def subs_cands(self):
        for i in self.t2.get_children(): self.t2.delete(i)
        sel = self.t.selection()
        if not sel or sel[0] not in self.slist: return
        cls, les, subj = self.slist[sel[0]]
        for rank, load, name, why in sub_candidates(date.fromisoformat(self.sdate.get()), les, cls, subj, self.sname.get()):
            self.t2.insert("", "end", iid=name, values=(name, ("★ " if rank == 0 else "") + why, load))
        if not self.t2.get_children(): self.t2.insert("", "end", values=("Свободных учителей на этот урок нет", "", ""))

    def subs_put(self, cls, les, teacher):
        d = date.fromisoformat(self.sdate.get())
        old = q("SELECT cabinet FROM schedule_changes WHERE class_name=? AND lesson=? AND valid_date=?", (cls, les, d.isoformat()))
        set_change(cls, d, les, teacher, old[0][0] if old else None)

    def subs_assign(self):
        sel, cand = self.t.selection(), self.t2.selection()
        if not sel or sel[0] not in self.slist: return messagebox.showinfo("Замены", "Выберите урок в верхней таблице.")
        if not cand or cand[0] not in teacher_profile(): return messagebox.showinfo("Замены", "Выберите учителя в нижней таблице.")
        cls, les, _ = self.slist[sel[0]]; self.subs_put(cls, les, cand[0]); self.subs_refresh(sel[0])

    def subs_undo(self):
        sel = self.t.selection()
        if not sel or sel[0] not in self.slist: return messagebox.showinfo("Замены", "Выберите урок в верхней таблице.")
        cls, les, _ = self.slist[sel[0]]; del_change(cls, self.sdate.get(), les); self.subs_refresh(sel[0])

    def subs_auto(self):
        d = date.fromisoformat(self.sdate.get()); done = manual = 0
        for iid, (cls, les, subj) in list(self.slist.items()):
            if q("SELECT 1 FROM schedule_changes WHERE class_name=? AND lesson=? AND valid_date=? AND teacher IS NOT NULL AND teacher!=''", (cls, les, d.isoformat())): continue
            c = [x for x in sub_candidates(d, les, cls, subj, self.sname.get()) if x[0] <= 1]
            if c: self.subs_put(cls, les, c[0][2]); done += 1
            else: manual += 1
        self.subs_refresh()
        messagebox.showinfo("Замены", f"Назначено замен: {done}\n" + (f"Нужно подобрать вручную: {manual} (нет свободных учителей этого предмета или класса)." if manual else "Все уроки закрыты."))

    # ---------- резервные копии ----------
    def page_backups(self):
        bar = self.bar()
        RButton(bar, text="Создать копию сейчас", command=self.bk_now, primary=True).pack(side="left")
        RButton(bar, text="Восстановить выбранную", command=self.bk_restore).pack(side="left", padx=6)
        RButton(bar, text="Открыть папку", command=self.bk_open).pack(side="left")
        tk.Label(self.body, bg="white", fg="#6f7d97", justify="left", wraplength=800, text=(
            f"Копия делается автоматически при каждом запуске программы, перед применением нового расписания и перед загрузкой из Excel. Хранятся последние {BACKUP_KEEP}. "
            "При восстановлении возвращается всё: расписание, звонки, данные и учётные записи.")).pack(anchor="w", padx=14)
        self.t = self.tree(("a", "b", "c"), ("Дата и время", "Когда сделана", "Размер"), (200, 320, 120)); self.bk_refresh()

    def bk_refresh(self):
        for i in self.t.get_children(): self.t.delete(i)
        for f, when, why, size in list_backups(): self.t.insert("", "end", iid=f, values=(when, why, f"{size // 1024} КБ"))

    def bk_now(self):
        try: backup_db("manual")
        except (OSError, sqlite3.Error) as e: return messagebox.showerror("Ошибка", str(e))
        self.bk_refresh()

    def bk_restore(self):
        sel = self.t.selection()
        if not sel: return messagebox.showinfo("Копии", "Выберите копию в списке.")
        if not messagebox.askyesno("Восстановить", "Текущие данные будут заменены данными из выбранной копии (учётные записи и пароли тоже вернутся к тому состоянию).\n"
                                                   "Перед этим программа сохранит копию текущего состояния. Продолжить?"): return
        try: restore_backup(sel[0])
        except (OSError, sqlite3.Error) as e: return messagebox.showerror("Ошибка", str(e))
        messagebox.showinfo("Готово", "Данные восстановлены."); self.show("home")

    def bk_open(self):
        d = backup_dir()
        try: os.startfile(d)
        except AttributeError: webbrowser.open(Path(d).as_uri())

    def page_changes(self):
        student = self.user["role"] == "student"
        rows = [r for r in all_changes() if not student or r[0].lower() == self.user["cls"]]
        jr = journal_rows(self.user["cls"] if student else None)
        nb = ttk.Notebook(self.body); nb.pack(fill="both", expand=True, padx=14, pady=(10, 14))
        f1, f2 = tk.Frame(nb, bg="white"), tk.Frame(nb, bg="white")
        nb.add(f1, text=f"Замены на дни ({len(rows)})"); nb.add(f2, text=f"Правки расписания ({len(jr)})")
        tk.Label(f1, bg="white", fg="#6f7d97", justify="left", wraplength=800, text=(
            "Замены учителя или кабинета на отдельные даты (за последние 7 дней и вперёд). Правки самого расписания (смена учителя, кабинета, перенос урока в таблице) "
            "смотрите на вкладке «Правки расписания».")).pack(anchor="w", padx=6, pady=(8, 0))
        if not student: RButton(self.bar(f1), text="Отменить выбранное изменение", command=self.cancel_sel).pack(side="left")
        self.t = self.tree(("a", "b", "c", "d", "e", "f"), ("Класс", "Дата", "Урок", "Предмет", "Учитель", "Кабинет"), (70, 100, 60, 180, 280, 130), parent=f1)
        if not rows: self.t.insert("", "end", values=("", "", "", "Замен на отдельные дни нет", "", ""))
        for cl, vd, les, subj, ot, nt, oc, nc in rows:
            self.t.insert("", "end", iid=f"{cl}|{vd}|{les}", values=(
                cl.upper(), date.fromisoformat(vd).strftime("%d.%m.%Y"), les, subj or "",
                f"{ot} → {nt}" if nt else "", f"{oc} → {nc}" if nc else ""))
        t2 = self.tree(("a", "b", "c", "d", "e"), ("Когда", "Кто", "Класс", "День и урок", "Что изменено"), (140, 170, 70, 130, 520), parent=f2)
        if not jr: t2.insert("", "end", values=("", "", "", "", "Правок расписания пока не было"))
        for ts, who, cls, day, les, text in jr:
            t2.insert("", "end", values=(datetime.strptime(ts, "%Y-%m-%d %H:%M").strftime("%d.%m.%Y %H:%M"), who, cls.upper(), f"{short_day(day)}, {les} урок" if les else "", text))
        if not rows and jr: nb.select(f2)

    def cancel_sel(self):
        for s in self.t.selection():
            cl, vd, les = s.split("|"); del_change(cl, vd, int(les))
        self.show("changes")

    def upload_page(self, title, kind, hint, fn, done):
        tk.Label(self.body, text=title, bg="white", fg=INK, font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(16, 4))
        tk.Label(self.body, text=hint, bg="white", fg="#6f7d97", justify="left").pack(anchor="w", padx=18)
        f = tk.Frame(self.body, bg="white"); f.pack(anchor="w", padx=18, pady=14)
        def tpl():
            p = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile=f"Шаблон_{kind}.xlsx")
            if p: shutil.copy(os.path.join(RES, "templates", f"{kind}.xlsx"), p)
        def load():
            p = filedialog.askopenfilename(filetypes=[("Excel", "*.xlsx")])
            if not p: return
            if kind == "schedule" and not messagebox.askyesno("Загрузка", "Текущее расписание будет заменено. Продолжить?"): return
            try: messagebox.showinfo("Готово", done(fn(p)))
            except ValueError as e: messagebox.showerror("Ошибка", str(e))
            self.show(self.key)
        RButton(f, text="Скачать шаблон Excel", command=tpl).pack(side="left", padx=(0, 8))
        RButton(f, text="Выбрать файл и загрузить", primary=True, command=load).pack(side="left")

    def page_upload(self):
        self.upload_page("Загрузить расписание", "schedule", "Скачайте шаблон, заполните его и загрузите.\nСтарое расписание будет заменено.",
                         import_schedule, lambda r: f"Расписание загружено.\nУроков: {r[0]}, классов: {r[1]}")

    def page_bells(self):
        self.upload_page("Расписание звонков", "bells", "Скачайте шаблон, заполните время уроков и загрузите.",
                         import_bells, lambda n: f"Расписание звонков добавлено.\nУроков: {n}")
        bar = self.bar()
        RButton(bar, text="Добавить / изменить звонок", command=self.bell_edit).pack(side="left")
        RButton(bar, text="Удалить выбранный", command=self.bell_del).pack(side="left", padx=6)
        self.t = self.tree(("a", "b"), ("Урок", "Время"), (120, 220))
        self.t.bind("<Double-1>", lambda e: self.bell_edit())
        for k, v in sorted(bells().items(), key=lambda x: int(x[0])): self.t.insert("", "end", iid=k, values=(f"{k} урок", v.replace(" ", "")))

if __name__ == "__main__":
    App().mainloop()
