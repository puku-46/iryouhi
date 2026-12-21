"""領収証・調剤明細書の読み取り文字から、日付・金額・医療機関・薬を拾い出す部品（Streamlit非依存）。"""
import datetime
import re


def find_dates(text):
    """文章の中から日付（和暦・西暦）を拾い、datetime.date のリストで返す。
    「令和」の「和」が読み取れず「令」だけになったものも拾う。"""
    found = []

    def add(y, m, d):
        try:
            found.append(datetime.date(y, m, d))
        except ValueError:
            pass

    for y, m, d in re.findall(r"(?:令和|令|和)\s*(元|\d{1,2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text):
        add(2018 + (1 if y == "元" else int(y)), int(m), int(d))
    for y, m, d in re.findall(r"(20\d{2})\s*[年/\-.]\s*(\d{1,2})\s*[月/\-.]\s*(\d{1,2})", text):
        add(int(y), int(m), int(d))
    for y, m, d in re.findall(r"\bR\s*(\d{1,2})\s*[./]\s*(\d{1,2})\s*[./]\s*(\d{1,2})", text):
        add(2018 + int(y), int(m), int(d))
    return found


STRONG_KEYS = ["領収金額", "領収額", "請求金額", "請求額", "ご請求", "窓口負担", "自己負担", "負担額", "負担金", "お支払", "支払額"]


WEAK_KEYS = ["合計"]


def find_amounts(text):
    num = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{2,7})")
    lines = text.splitlines()
    score, order = {}, []

    def add(s, w):
        v = int(s.replace(",", ""))
        if 10 <= v <= 2_000_000:
            if v not in score:
                score[v] = 0
                order.append(v)
            score[v] += w

    def first_number(s):
        for m in num.finditer(s):
            if s[m.end(): m.end() + 1] not in ("点", "%"):   # 「82点」「10%」は金額ではない
                return m.group(1)
        return None

    for keys, w in ((STRONG_KEYS, 3), (WEAK_KEYS, 1)):
        for key in keys:
            for i, line in enumerate(lines):
                pos = line.find(key)
                if pos < 0:
                    continue
                n = first_number(line[pos + len(key):])           # 言葉の「あとに」ある最初の数字
                if n is None and i + 1 < len(lines):
                    n = first_number(lines[i + 1])
                if n:
                    add(n, w)
    for m in re.finditer(r"¥\s*(\d[\d,]*)|(\d[\d,]*)\s*円", text):   # 円マークのついた数字
        add(m.group(1) or m.group(2), 1)
    ranked = sorted(order, key=lambda v: (-score[v], order.index(v)))
    return ranked[:8]


def find_hospital(text):
    pat = r"病院|医院|クリニック|診療所|薬局|歯科|医療センター|ファーマシー"
    best = ""
    for line in text.splitlines():
        line = line.strip()
        if not re.search(pat, line):
            continue
        line = re.sub(r"^.*?(医療機関名|機関名)\s*[:：。.]?\s*", "", line)   # 「保険医療機関名：」などの見出しを除く
        line = re.sub(r"[\s様]+$", "", line)
        if 2 <= len(line) <= 40:
            if re.search(r"病院|医院|クリニック|診療所|歯科|医療センター", line):
                return line                    # 病院・クリニックの名前を優先
            best = best or line
    return best


def guess_kind(text):
    """調剤（薬局）の書類か、診療（医療機関）の書類かを推測する"""
    return "調剤" if re.search(r"調剤明細書|調剤済|調剤基本料|薬剤料|薬学管理料|薬局", text) else "診療"


RX_UNIT = r"(?:T|錠|カプセル|C|包|瓶|本|g|mL|ml|枚|個|P|袋|セット|管|ボトル|キット|V|A)"


def find_drugs(text):
    """調剤明細書の「調剤」欄から、薬の名前・数量・日数・用法を拾い出す"""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    start = 0
    for i, l in enumerate(lines):
        if l == "調剤":                      # 明細表の区分欄の「調剤」。最後のものを起点にする
            start = i + 1
    head = re.compile(r"^[1-9]\s*(内服|外用|頓服|注射|内用)\s*(\S.*)$")
    drugs, cur = [], None
    for l in lines[start:]:
        if l.startswith("合計"):
            break
        m = head.match(l)
        if m and not re.match(r"(薬剤調製料|薬剤料|調剤)", m.group(2)):
            kind = "内服" if m.group(1) == "内用" else m.group(1)
            cur = {"薬名": m.group(2).strip(), "種別": kind, "数量": "", "日数": 0, "用法": ""}
            drugs.append(cur)
            continue
        if cur is None:
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?\s*" + RX_UNIT, l):
            cur["数量"] = l
        elif re.fullmatch(r"\d+日(?:分)?", l):
            cur["日数"] = int(re.match(r"\d+", l).group())
        else:
            cur["用法"] = (cur["用法"] + " " + l).strip()
    return drugs
