"""調剤明細書（表の形）から、薬の名前・数量・日数を取り出す部品。

Streamlit に依存しません。受付箱の2種類の読み取り文字（読取順／行を組み直した文字）を渡します。

    from drug_parse import find_drugs_table
    drugs, usage_hints = find_drugs_table(text_raw, text_lines)

    drugs        … [{"薬名", "種別", "数量", "日数", "用法"}, ...]（医療費アプリの処方の表と同じ項目）
    usage_hints  … 明細に出てくる服用のタイミング（朝食後・就寝前など）の候補。
                   表の形では、どの薬のものかが読み取れないので、候補として見せるだけです。

読み取りの考え方:
  ・薬の名前は、「読取順」の文字から探す（薬の名前が1行ずつ分かれているため）。読取順が空のときは、名前を取りません。
    名前の目印は、「剤形（錠・カプセルなど）＋含量（100mg など）」です。調剤料などの項目名とは、この含量で見分けます。
  ・数量（3錠）と日数（30日分）は、「行を組み直した文字」の中の、同じ行（または次の行）から取る。
  ・日数が取れなかった薬は、明細全体で日数が1種類（例：すべて30日分）のときだけ、それを入れる。
"""
import re

# 剤形（名前の目印）。外用の剤形は、種別を「外用」にするために分けています。
_ORAL = r"(?:OD錠|口腔内崩壊錠|チュアブル錠|錠|カプセル|ドライシロップ|シロップ|顆粒|細粒|散|内用液|液|ゼリー)"
_TOPICAL = r"(?:軟膏|クリーム|ローション|ゲル|テープ|パッチ|貼付剤|点眼液|点鼻液|吸入液|エアゾール|坐剤|座薬)"
_FORM = rf"(?:{_ORAL}|{_TOPICAL})"
_STRENGTH = r"[\d\.]+\s*(?:mg|g|μg|mcg|mL|ml|%|％|単位)"
_NAME = re.compile(
    rf"(?<![ァ-ヶー一-龥々A-Za-z0-9])"
    rf"(?P<name>[ァ-ヶー一-龥々A-Za-z][ァ-ヶー一-龥々A-Za-z0-9・\-]{{1,24}}?{_FORM}\s*{_STRENGTH}"
    rf"(?:\s*[「『(（][^」』)）\s]{{1,12}}[」』)）])?)"
)
_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*(錠|カプセル|包|g|mL|ml|枚|本|個|滴|回|袋|瓶)")
_DAYS = re.compile(r"(\d+)\s*日分")
_LEADING_QTY = re.compile(r"^(?:\d+\s+)?\d+(?:\.\d+)?\s*(?:錠|カプセル|包|g|mL|ml|枚|本|個|滴|回|袋|瓶)")
_USAGE = re.compile(r"朝夕食後|朝食後|昼食後|夕食後|毎食後|就寝前|寝る前|朝食前|昼食前|夕食前|食前|食間|起床時|(?<![料科])頓服|必要時")


def _squeeze(s):
    return re.sub(r"\s+", "", s)


def _kind(name):
    return "外用" if re.search(_TOPICAL, name) else "内服"


def _names_from(text):
    """文字（行ごと）から、薬の名前を出てくる順に取り出す。同じ名前は1回だけ"""
    out, seen = [], set()
    for line in text.splitlines():
        for m in _NAME.finditer(line):
            name = re.sub(r"\s+", " ", m.group("name")).strip()
            key = _squeeze(name)
            if key not in seen:
                seen.add(key)
                out.append(name)
    return out


def _tail_after(lines, name):
    """行を組み直した文字の中で、薬の名前のあとの文字（同じ行の残り＋数量で始まる次の行）を返す。見つからなければ None"""
    pat = re.compile(r"\s*".join(re.escape(ch) for ch in _squeeze(name)))
    for i, line in enumerate(lines):
        m = pat.search(line)
        if not m:
            continue
        rest = line[m.end():]
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        # 同じ行に、次の薬の名前が来ていたら、そこで切る
        cut = _NAME.search(rest)
        if cut:
            rest = rest[:cut.start()]
        tail = rest
        if _LEADING_QTY.match(nxt):
            nxt_cut = _NAME.search(nxt)
            tail += " " + (nxt[:nxt_cut.start()] if nxt_cut else nxt)
        return tail
    return None


def find_drugs_table(text_raw, text_lines=""):
    """表の形の調剤明細書から、薬を取り出す。（薬のリスト, 服用タイミングの候補）を返す"""
    text_raw, text_lines = text_raw or "", text_lines or ""
    names = _names_from(text_raw)          # 名前は、1行ずつ分かれている「読取順」の文字から取る（組み直した文字は、列が混ざるため使わない）
    lines = text_lines.splitlines()

    all_days = set(int(d) for d in _DAYS.findall(text_raw + "\n" + text_lines))
    default_days = next(iter(all_days)) if len(all_days) == 1 else 0

    drugs = []
    for name in names:
        qty, days = "", 0
        tail = _tail_after(lines, name) if lines else None
        if tail:
            mq = _QTY.search(tail)
            if mq:
                qty = mq.group(1) + mq.group(2)
            md = _DAYS.search(tail)
            if md:
                days = int(md.group(1))
        drugs.append({"薬名": name, "種別": _kind(name), "数量": qty, "日数": days or default_days, "用法": ""})

    hints = []
    for u in _USAGE.findall(text_raw or text_lines):
        if u not in hints:
            hints.append(u)
    return drugs, hints
