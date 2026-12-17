"""受付箱（Googleスプレッドシート）の読み書き部品。

OCR受付アプリ（書き込み側）と、家計簿・医療費アプリ（取り込み側）の両方で使い回します。
このファイルは Streamlit に依存しません（認証情報とシートIDは、呼び出す側から渡します）。

列構成（1行目はヘッダー）:
    A ID / B 受付日時 / C 宛先 / D 状態 / E 本文 / F 本文(読取順) / G エンジン / H 取込日時 / I 備考

使い方（OCRアプリ側）:
    from inbox import add_to_inbox
    add_to_inbox(creds_info, sheet_id, "医療費", 行文字, 読取順文字, "Google Vision")

使い方（家計簿・医療費アプリ側）:
    from inbox import list_pending, mark_imported
    items = list_pending(creds_info, sheet_id, "家計簿")     # 未処理の行（辞書のリスト）
    ...取り込み処理...
    mark_imported(creds_info, sheet_id, items[0]["ID"])      # 状態を「取込済」にする
"""
import datetime
import uuid

import gspread

SHEET_NAME = "受付箱"
HEADERS = ["ID", "受付日時", "宛先", "状態", "本文", "本文(読取順)", "エンジン", "取込日時", "備考"]
COL_STATE = 4        # D列：状態
COL_TEXT = 5         # E列：本文（行を組み直した文字）
COL_TEXT_RAW = 6     # F列：本文（読取順）
COL_IMPORTED = 8     # H列：取込日時
CLEARED_MARK = "（取込後に削除）"
MAX_CELL = 49000     # スプレッドシートの1セル上限（5万字）に収まるように切る

JST = datetime.timezone(datetime.timedelta(hours=9))


def _now():
    return datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")


def _clip(s):
    return (s or "")[:MAX_CELL]


def _worksheet(creds_info, sheet_id):
    """受付箱シートを開く。無ければヘッダー付きで作る。"""
    gc = gspread.service_account_from_dict(dict(creds_info))
    book = gc.open_by_key(sheet_id)
    try:
        return book.worksheet(SHEET_NAME)
    except gspread.WorksheetNotFound:
        ws = book.add_worksheet(SHEET_NAME, rows=200, cols=len(HEADERS))
        ws.append_row(HEADERS)
        return ws


def add_to_inbox(creds_info, sheet_id, dest, text_lines, text_raw, engine, memo=""):
    """受付箱に1行追記して、その行のIDを返す。dest は「家計簿」か「医療費」。"""
    ws = _worksheet(creds_info, sheet_id)
    item_id = uuid.uuid4().hex[:8]
    ws.append_row(
        [item_id, _now(), dest, "未処理", _clip(text_lines), _clip(text_raw), engine, "", memo],
        value_input_option="RAW",          # 「=」で始まる文字が数式として動かないように、そのまま書く
    )
    return item_id


def list_pending(creds_info, sheet_id, dest):
    """宛先が dest で、状態が「未処理」の行を、新しい順の辞書リストで返す。"""
    ws = _worksheet(creds_info, sheet_id)
    rows = ws.get_all_records(numericise_ignore=["all"])    # IDなどが数値に化けないように
    pending = [r for r in rows if r.get("宛先") == dest and r.get("状態") == "未処理"]
    return list(reversed(pending))


def _clear_text(ws, row):
    """本文の2つの列（E・F）を消す。診療内容などの文字を、スプレッドシートに残さないために使う"""
    ws.update_cell(row, COL_TEXT, CLEARED_MARK)
    ws.update_cell(row, COL_TEXT_RAW, CLEARED_MARK)


def mark_imported(creds_info, sheet_id, item_id, clear_text=False):
    """指定IDの行を「取込済」にして、取込日時を入れる。clear_text=True なら、本文も消す。見つからなければ False。"""
    ws = _worksheet(creds_info, sheet_id)
    cell = ws.find(str(item_id), in_column=1)
    if cell is None:
        return False
    ws.update_cell(cell.row, COL_STATE, "取込済")
    ws.update_cell(cell.row, COL_IMPORTED, _now())
    if clear_text:
        _clear_text(ws, cell.row)
    return True


def mark_discarded(creds_info, sheet_id, item_id, clear_text=False):
    """指定IDの行を「破棄」にする（間違えて送った行などに）。clear_text=True なら、本文も消す。見つからなければ False。"""
    ws = _worksheet(creds_info, sheet_id)
    cell = ws.find(str(item_id), in_column=1)
    if cell is None:
        return False
    ws.update_cell(cell.row, COL_STATE, "破棄")
    if clear_text:
        _clear_text(ws, cell.row)
    return True
