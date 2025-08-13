from pathlib import Path
import sys
import re
import pdfplumber as pdf


HEADER_KEYWORDS = ["наименование", "кол-во", "количество", "цена", "валюта", "скидка", "ндс"]

# ключевые метки колонок в ожидаемом порядке (берём простые «якорные» слова)
HEADER_ANCHORS = [
    ("poz", ["поз"]),                          # Поз
    ("name", ["наименование"]),                # Наименование
    ("pic", ["рис"]),                          # Рис
    ("qty", ["кол", "кол-во", "количество"]),  # Кол-во
    ("price", ["цена"]),                       # Цена (подойдёт и "Цена за шт.")
    ("curr", ["валюта"]),                      # Валюта
    ("disc", ["скидка"]),                      # Скидка
]


def fallback_preview_text_like_table(path: str, page_index: int, max_rows: int = 8):
    with pdf.open(path) as f:
        page = f.pages[page_index - 1]
        raw = page.extract_text() or ""
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    hdr_idx = find_header_index(lines)
    if hdr_idx is None:
        print("Шапка не найдена, первые строки...")
        for ln in lines[:10]:
            print(ln)
        return

    print(f"Строка #{hdr_idx}: {lines[hdr_idx]}")
    print("\nСтроки после шапки:")
    after = lines[hdr_idx + 1: hdr_idx + 1 + max_rows]
    for ln in after:
        print(ln)
    rest = max(0, len(lines) - (hdr_idx + 1 + max_rows))
    if rest:
        print(f"... и еще {rest} строк")


def find_average_coords_columns(hdr_idx, lines):
    header_line = lines[hdr_idx]
    anchors = []
    for label, keys in HEADER_ANCHORS:
        for w in header_line["words"]:
            if any(k in norm(w["text"]) for k in keys):
                anchors.append((label, (w["x0"] + w["x1"]) / 2.0))
                break
    anchors.sort(key=lambda t: t[1])
    labels_order = [lab for lab, _ in anchors]
    xs = [x for _, x in anchors]
    return labels_order, xs


def build_column_bounds_smart(page, lines, hdr_idx,
                              n_lines=8, bin_size=2.0, smooth=5,
                              window=35, margin=3.0):
    labels_order, xs = find_average_coords_columns(hdr_idx, lines)
    start = hdr_idx + 1
    end = min(len(lines), start + n_lines)
    roi_words = [w for ln in lines[start:end] for w in ln["words"]]

    x_min = min(w["x0"] for w in roi_words)
    x_max = max(w["x1"] for w in roi_words)

    #гистограмма плотности
    n_bins = max(1, int((x_max - x_min) / bin_size))
    hist = [0.0] * n_bins

    # метод для заполнения бинов гистограммы
    def add_seg(x0, x1, weight=1.0):
        i0 = max(0, int((x0 - x_min) / bin_size)) # Вычисляем индекс первого бина, в который попадает х0
        i1 = min(n_bins - 1, int((x1 - x_min) / bin_size)) # Вычисляем индекс последного бина, в который попадает х1
        for i in range(i0, i1 + 1): # Заполняем бины гистограммы
            hist[i] += weight

    for w in roi_words:
        add_seg(w["x0"], w["x1"], weight=(w["x1"] - w["x0"]))

    if smooth > 1:
        sm = [0.0] * n_bins
        half = smooth // 2
        for i in range(n_bins):
            total = 0.0; cnt = 0
            for j in range (i - half, i + half + 1):
                if 0 <= j < n_bins:
                    total += hist[j]; cnt += 1
            sm[i] = total / cnt if cnt else 0
        hist = sm

    mid_bounds = []
    for i in range (len(xs) - 1):
        a, b = xs[i], xs[i + 1]
        lo = max(0, int(((min(a, b) - window) - x_min) / bin_size))
        hi = min(n_bins - 1, int(((max(a, b) + window) - x_min) / bin_size))
        core_lo = max(lo, int(((min(a, b)) - x_min) / bin_size))
        core_hi = min(hi, int(((max(a, b)) - x_min) / bin_size))
        if core_lo >= core_hi:
            idx = (core_lo + core_hi) // 2
        else:
            idx = min(range(core_lo, core_hi + 1), key=lambda j: hist[j])
        x_b = x_min + (idx + 0.5) * bin_size
        mid_bounds.append(x_b)

    # 5) внешние границы по данным (с запасом)
    left_bound = x_min - margin
    right_bound = x_max + margin
    return [left_bound] + mid_bounds + [right_bound], labels_order


def norm(s: str) -> str:

    s = s.lower().replace("ё", "е")
    s = re.sub(r"[^\w\s-]", " ", s)  # уберём пунктуацию
    s = " ".join(s.split())
    return s


def split_poz_and_move_to_name(poz_text: str, name_text: str) -> tuple[str, str]:
    m = re.match(r"^\s*(\d+)\s*(.*)$", poz_text or "")
    if not m:
        return (poz_text or "").strip(), (name_text or "").strip()
    poz = m.group(1)
    rest = m.group(2).strip()
    if rest:
        name_text = (rest + " " + (name_text or "")).strip()
    return poz, (name_text or "").strip()


def group_words_into_lines(words, y_tol=3.0):
    if not words:
        return []

    words = sorted(words, key=lambda w: (w["top"], w["x0"])) # упорядочиваем слова по вертикали,
                                                             # затем в пределах строки по горизонтали
    lines = []
    cur = {"top": words[0]["top"], "words": []} # берем вертикальную координату первого слова
    for w in words:
        if abs(w["top"] - cur["top"]) < y_tol: #
            cur["words"].append(w)
        else:
            cur["words"].sort(key=lambda ww: ww["x0"]) # упорядочиваем слова в строке слева направо
            cur["text"] = " ".join(ww["text"] for ww in cur["words"])
            lines.append(cur)
            cur = {"top": w["top"], "words": [w]}
    cur["words"].sort(key=lambda ww: ww["x0"])
    cur["text"] = " ".join(ww["text"] for ww in cur["words"])
    lines.append(cur)
    return lines


def find_header_line_idx(lines):
    best_i, best_score = None, 0
    for i, ln in enumerate(lines):
        s = norm(ln["text"])
        score = 0
        for _, keys in HEADER_ANCHORS:
            if any(k in s for k in keys):
                score += 1
        if score > best_score:
            best_i, best_score = i, score
    return best_i if best_score >= 2 else None


def build_column_bounds(hdr_idx, lines):
    header_line = lines[hdr_idx]
    anchors = []
    for label, keys in HEADER_ANCHORS:
        found = None
        for w in header_line["words"]:
            wnorm = norm(w["text"])
            if any(k in wnorm for k in keys):
                found = w
                break
        if found:
            anchors.append((label, (found["x0"] + found["x1"]) / 2.0))

    # if len(anchors) < 2:
    #     return None, None

    anchors.sort(key=lambda t: t[1])


    labels_order = [lab for lab, _ in anchors]
    xs = [x for _, x in anchors]

    bounds = []

    left = header_line["words"][0]["x0"]
    right = header_line["words"][-1]["x1"]

    mids = [(xs[i] + xs[i+1]) / 2.0 for i in range(len(xs) - 1)]
    bounds = [left - 2.0] + mids + [right + 2.0]
    return bounds, labels_order


def cut_line_into_columns(line_words, bounds):
    cols = [""] * (len(bounds) - 1)
    for w in line_words:
        x = (w["x0"] + w["x1"]) / 2.0
        for i in range(len(bounds) - 1):
            if bounds[i] <= x < bounds[i + 1]:
                cols[i] = (cols[i] + " " + w["text"].strip())
                break
    return cols


def detect_pdf_kind(path: str):
    p = Path(path)
    if not p.exists():
        print("File not found")
        sys.exit(1)

    with pdf.open(path) as f:
        kinds = []
        for i, page in enumerate(f.pages, start=1):
            try:
                has_chars = bool(getattr(page, 'chars', []))
                has_text = bool((page.extract_text() or "").strip())
                has_images = bool(getattr(page, "images", []))

                if has_chars or has_text:
                    kind = "text"
                elif has_images:
                    kind = "scan"
                else:
                    kind = "unknown"

                kinds.append((i, kind, has_images))
            except Exception as e:
                kinds.append((i, "error", False))
    total = len(kinds)
    text_pages = sum(1 for _, k, _ in kinds if k == "text")
    scan_pages = sum(1 for _, k, _ in kinds if k == "scan")
    unknown_pages = sum(1 for _, k, _ in kinds if k == "unknown")
    error_pages = sum(1 for _, k, _ in kinds if k == "error")

    print(f"Файл: {p.name}")
    print(f"Всего страниц: {total} | текстовых: {text_pages} | сканов: {scan_pages} | неизвестно: {unknown_pages} | ошибок: {error_pages}\n")
    for idx, kind, has_img in kinds:
        extra = " (есть изображения)" if has_img else ""
        print(f"стр. {idx:>3}: {kind}{extra}")
    return kinds


def preview_text_pages(path: str, kinds, max_lines: int = 20):
    text_page_indexes = [i for (i, k, _) in kinds if k == "text"]
    if not text_page_indexes:
        print("\nТекстовых страниц нет — пропускаю предпросмотр текста.")
        return

    with pdf.open(path) as f:
        for i in text_page_indexes:
            page = f.pages[i-1]
            raw = page.extract_text() or ""
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            print(f"\n--------- Страница {i} ---------")
            if not lines:
                print("(пусто)")
                continue
            for ln in lines[:max_lines]:
                print(ln)
            if len(lines) > max_lines:
                print(f"... и ещё {len(lines) - max_lines} строк")


def extract_tables_on_page(page):
    tables = page.extract_tables() or []

    if tables:
        return tables

    tables = page.extract_tables(table_settings={
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "intersection_tolerance": 5,
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 3,
        "min_words_vertical": 2,
        "min_words_horizontal": 1,
        "text_tolerance": 2,
    }) or []

    if tables:
        return tables

    tables = page.extract_tables(table_settings={
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "text_tolerance": 3,
    }) or []

    if tables:
        return tables


def find_header_index(lines):
    for idx, raw in enumerate(lines):
        s = raw.lower()
        if sum(kw in s for kw in HEADER_KEYWORDS) >= 2:
            return idx
    return None


def preview_tables_with_fallback(path: str, kinds, max_rows: int = 5):
    text_page_indexes = [i for (i, k, _) in kinds if k == "text"]
    if not text_page_indexes:
        print("\n(Текстовых страниц нет — искать таблицы бессмысленно)")
        return
    found_any = False

    print("\n=== Поиск таблиц на текстовых страницах ===")


    with pdf.open(path) as f:
        for i in text_page_indexes:
            page = f.pages[i-1]
            tables = extract_tables_on_page(page) or []
            if not tables:
                continue

            found_any = True
            print(f"стр. {i}: найдено таблиц — {len(tables)}")
            t = tables[0]
            print("\nПредпросмотр первой таблицы (первые строки):")
            for row in t[:max_rows]:
                cells = [(c or "").replace("\n", " ").strip() for c in row]
                print(" | ".join(cells))
            if len(tables) > max_rows:
                print(f"... и ещё {len(t) - max_rows} строк в этой таблице")
                break

    if found_any:
        return

    # Если таблицы не найдены стандартным способом, пытаемся установить границы таблицы
    first_page = text_page_indexes[0]
    with pdf.open(path) as f:
        page = f.pages[first_page - 1]
        words = page.extract_words(use_text_flow=True, keep_blank_chars=False) or []
        lines = group_words_into_lines(words, y_tol=3.0)
    hdr_idx = find_header_line_idx(lines)

    header_line = lines[hdr_idx]
    print(f"Шапка найдена (строка #{hdr_idx}): {header_line['text']}")

    bounds, labels = build_column_bounds_smart(page, lines, hdr_idx)

    if not bounds:
        print("Не удалось определить границы колонок")
        return

    print("Колонки (слева направо):", ", ".join(labels))
    print("\nПредпросмотр строк после шапки:")

    # карта индексов нужных колонок
    label_to_idx = {lab: i for i, lab in enumerate(labels)}
    poz_i  = label_to_idx.get("poz")
    name_i = label_to_idx.get("name")

    shown = 0
    buffer_row = None  # сюда будем накапливать текущую строку (для склейки описаний)

    for li in lines[hdr_idx + 1:]:
        cols = cut_line_into_columns(li["words"], bounds)

        # пропускаем пустое/служебное
        if not any(c.strip() for c in cols):
            continue

        # правка: отделить номер позиции и прилипший текст
        if poz_i is not None and name_i is not None:
            poz, name = split_poz_and_move_to_name(cols[poz_i], cols[name_i])
            cols[poz_i], cols[name_i] = poz, name

        # решаем: это новая строка (есть номер позиции) или продолжение предыдущей?
        is_new_row = False
        if poz_i is not None and cols[poz_i] and cols[poz_i].isdigit():
            is_new_row = True

        if is_new_row:
            # печатаем предыдущую, если была
            if buffer_row is not None:
                print(" | ".join(buffer_row))
                shown += 1
                if shown >= max_rows:
                    remaining = len(lines) - (hdr_idx + 1 + shown)
                    if remaining > 0:
                        print(f"... и ещё {remaining} строк")
                    break
            buffer_row = cols
        else:
            # продолжение описания: доклеим к name
            if buffer_row is None:
                # если нет начатой строки — просто пропустим такие хвосты
                continue
            if name_i is not None and cols[name_i].strip():
                buffer_row[name_i] = (buffer_row[name_i] + " " + cols[name_i]).strip()
            # можно расширить: при желании склеивать ещё и цену/валюту, если они вдруг в этой строке

    # напечатать последнюю накопленную строку
    if buffer_row is not None and shown < max_rows:
        print(" | ".join(buffer_row))


if __name__ =="__main__":
    if len(sys.argv) < 2:
        script_dir = Path(__file__).resolve().parent
        project_dir = script_dir.parent  # ← на каталог выше
        filename = (project_dir / "data" / "example.pdf").resolve()
    else:
        filename = sys.argv[1]

    kinds = detect_pdf_kind(filename)
    #preview_text_pages(filename, kinds)
    preview_tables_with_fallback(filename, kinds)