import datetime
import hmac
import json
import re
from pathlib import Path

import pandas as pd
import streamlit as st

from inbox_tab_medical import render_inbox_tab
from kakeibo_sync import monthly_totals, sync_month_to_kakeibo
from med_parse import find_amounts, find_dates, find_drugs, find_hospital, guess_kind

st.set_page_config(page_title="医療費アプリ", page_icon="🏥")

# ==========================================
# 設定
# ==========================================
MED_FILE = Path(__file__).parent / "iryohi.csv"      # ローカル実行用（スプレッドシート未設定のとき）
MED_SHEET = "医療明細"
HEADERS = ["日付", "受診者", "医療機関", "金額", "支払方法", "病名", "メモ", "登録日時", "区分"]
KIND_OPTIONS = ["診療", "調剤"]

RX_FILE = Path(__file__).parent / "shohou.csv"
RX_SHEET = "処方"
RX_HEADERS = ["日付", "受診者", "薬名", "種別", "数量", "日数", "用法", "処方元", "登録日時", "病名"]
RX_KINDS = ["内服", "外用", "頓服", "注射", "その他"]
PAY_METHODS = ["現金", "カード", "QR"]
QR_AS_CARD = False      # QR決済の支払い元がクレジットカードなら True（カード利用額に含める）

# 家族の名前の一覧（登録のとき、ここから選ぶ）。増やすときは画面の「家族の管理」から追加できる
FAMILY_FILE = Path(__file__).parent / "family.txt"
FAMILY_SHEET = "家族"
FAMILY_HEADERS = ["氏名"]
DEFAULT_FAMILY = ["泰博", "多美", "萌花"]


# ==========================================
# パスワード（Secrets に APP_PASSWORD があるときだけ入力を求める）
# ==========================================
@st.cache_resource
def _login_failures():
    return []


def check_password():
    try:
        password = st.secrets.get("APP_PASSWORD")
    except Exception:
        password = None
    if not password:
        return True
    if st.session_state.get("authed"):
        return True
    now = datetime.datetime.now().timestamp()
    fails = _login_failures()
    fails[:] = [t for t in fails if now - t < 600]
    if len(fails) >= 10:
        st.error("パスワードの入力失敗が続いたため、しばらく入力できません。10分ほど待ってからお試しください。")
        return False
    entered = st.text_input("パスワード", type="password")
    if entered:
        if hmac.compare_digest(entered.encode("utf-8"), str(password).encode("utf-8")):
            st.session_state["authed"] = True
            st.rerun()
        else:
            fails.append(now)
            st.error("パスワードが違います。")
    return False


# ==========================================
# 保存先（医療費専用のスプレッドシート / ローカルCSV）
# ==========================================
def use_sheets():
    try:
        return "gspread" in st.secrets and "MEDICAL_SPREADSHEET_ID" in st.secrets
    except Exception:
        return False


@st.cache_resource
def get_sheet(name, headers):
    import gspread

    creds = json.loads(st.secrets["gspread"]["json_secrets"])
    gc = gspread.service_account_from_dict(creds)
    sh = gc.open_by_key(st.secrets["MEDICAL_SPREADSHEET_ID"])
    try:
        ws = sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=name, rows=1000, cols=max(10, len(headers)))
    vals = ws.get_all_values()
    if not vals:
        ws.update(range_name="A1", values=[list(headers)])
    else:
        first = [str(h).strip() for h in vals[0]]
        if first[: len(headers)] != list(headers):
            if first and first[0] == headers[0]:
                ws.update(range_name="A1", values=[list(headers)])     # 古い形式の見出し：新しい列を足す
            else:
                ws.insert_row(list(headers), 1)                         # 見出し行が無い：先頭に挿入
    return ws


def get_ws():
    return get_sheet(MED_SHEET, tuple(HEADERS))


def normalize(df):
    df = df.loc[:, ~df.columns.duplicated()]      # 見出しが重複していても、最初の列だけを使う
    df = df.reindex(columns=HEADERS).copy()
    df["日付"] = pd.to_datetime(df["日付"], errors="coerce")
    df = df.dropna(subset=["日付"])
    df["金額"] = pd.to_numeric(df["金額"], errors="coerce").fillna(0).astype(int)
    for c in HEADERS:
        if c not in ("日付", "金額"):
            df[c] = df[c].fillna("").astype(str)
    return df.reset_index(drop=True)


def read_fresh():
    if use_sheets():
        vals = get_ws().get_all_values()
        if len(vals) < 2:
            return normalize(pd.DataFrame(columns=HEADERS))
        header = [str(h).strip() for h in vals[0]]
        body = [(list(r) + [""] * len(header))[: len(header)] for r in vals[1:]]
        return normalize(pd.DataFrame(body, columns=header))
    if not MED_FILE.exists():
        return normalize(pd.DataFrame(columns=HEADERS))
    return normalize(pd.read_csv(MED_FILE, encoding="utf_8_sig", dtype=str, keep_default_na=False))


@st.cache_data(ttl=20, show_spinner=False)
def load_data():
    return read_fresh()


def write_all(df):
    out = df.reindex(columns=HEADERS).copy()
    out["日付"] = pd.to_datetime(out["日付"]).dt.strftime("%Y-%m-%d")
    if use_sheets():
        ws = get_ws()
        ws.clear()
        o = out.astype(object).where(out.notna(), "")
        ws.update(range_name="A1", values=[list(HEADERS)] + o.values.tolist())
    else:
        out.to_csv(MED_FILE, index=False, encoding="utf_8_sig")
    st.cache_data.clear()


def append_row(record):
    if use_sheets():
        get_ws().append_row([record[c] for c in HEADERS], value_input_option="RAW", table_range="A1")
        st.cache_data.clear()
    else:
        df = read_fresh()
        df["日付"] = df["日付"].dt.strftime("%Y-%m-%d")
        df = pd.concat([df, pd.DataFrame([record])], ignore_index=True)
        write_all(normalize(df))


def normalize_rx(df):
    df = df.loc[:, ~df.columns.duplicated()]
    df = df.reindex(columns=RX_HEADERS).copy()
    df["日付"] = pd.to_datetime(df["日付"], errors="coerce")
    df = df.dropna(subset=["日付"])
    df["日数"] = pd.to_numeric(df["日数"], errors="coerce").fillna(0).astype(int)
    for c in RX_HEADERS:
        if c not in ("日付", "日数"):
            df[c] = df[c].fillna("").astype(str)
    return df.reset_index(drop=True)


def read_rx_fresh():
    if use_sheets():
        vals = get_sheet(RX_SHEET, tuple(RX_HEADERS)).get_all_values()
        if len(vals) < 2:
            return normalize_rx(pd.DataFrame(columns=RX_HEADERS))
        header = [str(h).strip() for h in vals[0]]
        body = [(list(r) + [""] * len(header))[: len(header)] for r in vals[1:]]
        return normalize_rx(pd.DataFrame(body, columns=header))
    if not RX_FILE.exists():
        return normalize_rx(pd.DataFrame(columns=RX_HEADERS))
    return normalize_rx(pd.read_csv(RX_FILE, encoding="utf_8_sig", dtype=str, keep_default_na=False))


@st.cache_data(ttl=20, show_spinner=False)
def load_rx():
    return read_rx_fresh()


def write_rx_all(df):
    out = df.reindex(columns=RX_HEADERS).copy()
    out["日付"] = pd.to_datetime(out["日付"]).dt.strftime("%Y-%m-%d")
    if use_sheets():
        ws = get_sheet(RX_SHEET, tuple(RX_HEADERS))
        ws.clear()
        o = out.astype(object).where(out.notna(), "")
        ws.update(range_name="A1", values=[list(RX_HEADERS)] + o.values.tolist())
    else:
        out.to_csv(RX_FILE, index=False, encoding="utf_8_sig")
    st.cache_data.clear()


def append_rx(records):
    if use_sheets():
        get_sheet(RX_SHEET, tuple(RX_HEADERS)).append_rows(
            [[r[c] for c in RX_HEADERS] for r in records], value_input_option="RAW", table_range="A1"
        )
        st.cache_data.clear()
    else:
        df = read_rx_fresh()
        df["日付"] = df["日付"].dt.strftime("%Y-%m-%d")
        df = pd.concat([df, pd.DataFrame(records)], ignore_index=True)
        write_rx_all(normalize_rx(df))


def sync_kakeibo(ym):
    """その月の合計を家計簿に反映する。設定がなければ何もしない。失敗しても医療費の保存は残る。"""
    try:
        if "KAKEIBO_SPREADSHEET_ID" not in st.secrets:
            return None, None
    except Exception:
        return None, None
    try:
        total, card = monthly_totals(read_fresh(), ym, QR_AS_CARD)
        return sync_month_to_kakeibo(ym, total, card), None
    except Exception as e:
        return None, f"家計簿への反映に失敗しました（{type(e).__name__}）。保存自体はできています。"



# ==========================================
# 家族の名前
# ==========================================
def _save_member(name):
    if use_sheets():
        get_sheet(FAMILY_SHEET, tuple(FAMILY_HEADERS)).append_row([name], value_input_option="RAW", table_range="A1")
    else:
        with open(FAMILY_FILE, "a", encoding="utf-8") as f:
            f.write(name + "\n")


@st.cache_data(ttl=20, show_spinner=False)
def load_family():
    if use_sheets():
        vals = get_sheet(FAMILY_SHEET, tuple(FAMILY_HEADERS)).get_all_values()
        names = [r[0].strip() for r in vals[1:] if r and r[0].strip()]
    elif FAMILY_FILE.exists():
        names = [l.strip() for l in FAMILY_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    else:
        names = []
    if not names:                                   # 最初の1回だけ、初期の家族を登録する
        for n in DEFAULT_FAMILY:
            _save_member(n)
        names = list(DEFAULT_FAMILY)
    return names


def add_member(name):
    _save_member(name)
    st.cache_data.clear()


def rename_people(mapping):
    """記録の中の受診者名を、まとめて書き換える（表記ゆれの統一）。{旧名: 新名}"""
    med = read_fresh()
    med["受診者"] = med["受診者"].replace(mapping)
    write_all(med)
    rx = read_rx_fresh()
    rx["受診者"] = rx["受診者"].replace(mapping)
    write_rx_all(rx)


def split_conds(v):
    return [x.strip() for x in re.split(r"[、,・]", v) if x.strip()]


def table_with_detail(full, cols, key):
    """表を表示し、行をクリックすると、その行の全項目（長い文章も省略せずに）を下に出す"""
    show = full[cols].copy()
    for c in show.columns:
        if pd.api.types.is_datetime64_any_dtype(show[c]):
            show[c] = show[c].dt.strftime("%Y-%m-%d")
    try:
        ev = st.dataframe(show, hide_index=True, on_select="rerun", selection_mode="single-row", key=key)
        rows = list(ev.selection.rows) if ev is not None else []
    except TypeError:                                   # 行の選択に対応していない古い版のとき
        st.dataframe(show, hide_index=True)
        rows = []
    if rows and rows[0] < len(full):
        r = full.iloc[rows[0]]
        lines = []
        for c in full.columns:
            if c in ("登録日時", "年月"):
                continue
            v = r[c]
            if isinstance(v, pd.Timestamp):
                v = v.strftime("%Y-%m-%d")
            if str(v).strip() in ("", "0") and c == "日数":
                continue
            if str(v).strip() == "":
                continue
            lines.append(f"- **{c}**：{v}")
        st.info("選んだ記録の詳細\n\n" + "\n".join(lines))
    else:
        st.caption("表の行をクリックすると、詳しい内容が下に表示されます。")


# ==========================================
# 画面1：登録
# ==========================================
def render_manual(family):
    df_med = load_data()
    ver = st.session_state.get("manual_ver", 0)
    k = f"man{ver}_"
    flash = st.session_state.pop("flash_manual", None)
    if flash:
        st.success(flash)

    d_in = st.date_input("診療日・調剤日", datetime.date.today(), key=k + "d")
    person = st.selectbox("受診者", [""] + family, key=k + "p")
    kind = st.radio("区分", KIND_OPTIONS, horizontal=True, key=k + "k")
    hosp = st.text_input("医療機関（受診先・処方元）", key=k + "h")
    amt = st.number_input("窓口で支払った金額（円）", min_value=0, step=10, key=k + "a")
    pay = st.radio("支払方法", PAY_METHODS, horizontal=True, key=k + "pay")

    past = set()
    for v in list(df_med["病名"]) + list(load_rx()["病名"]):
        past.update(split_conds(v))
    pick = st.multiselect("病名・受診の理由（過去に入力したものから選べます）", sorted(past), key=k + "cp")
    new = st.text_input("病名・受診の理由（新しいものはこちら。複数は「、」で区切る）", key=k + "cn")
    conds = list(dict.fromkeys(pick + split_conds(new)))
    memo = st.text_input("症状・体調などのメモ（任意）", key=k + "m")

    rx_df = None
    if kind == "調剤":
        st.markdown("**💊 処方された薬**（行は表の下の＋で増やせます）")
        cols = ["薬名", "種別", "数量", "日数", "用法", "病名"]
        base = pd.DataFrame(columns=cols)
        base["日数"] = base["日数"].astype(int)
        rx_df = st.data_editor(
            base, num_rows="dynamic", hide_index=True, key=k + "rx",
            column_config={
                "種別": st.column_config.SelectboxColumn(options=RX_KINDS),
                "日数": st.column_config.NumberColumn(min_value=0, step=1, format="%d"),
                "病名": st.column_config.SelectboxColumn(options=conds) if conds else st.column_config.TextColumn(),
            },
        )

    if st.button("登録する", type="primary", key=k + "save"):
        if not person:
            st.warning("受診者を選んでください。")
        elif amt == 0:
            st.warning("金額が0円です。金額を入力してください。")
        else:
            dup = bool(((df_med["日付"] == pd.Timestamp(d_in)) & (df_med["医療機関"] == hosp.strip())
                        & (df_med["金額"] == int(amt))).any())
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ds = d_in.strftime("%Y-%m-%d")
            append_row({"日付": ds, "受診者": person, "医療機関": hosp.strip(), "金額": int(amt), "支払方法": pay,
                        "病名": "、".join(conds), "メモ": memo.strip(), "登録日時": now, "区分": kind})
            n_rx = 0
            if rx_df is not None:
                recs = []
                for _, r in rx_df.iterrows():
                    name = "" if pd.isna(r.get("薬名")) else str(r.get("薬名")).strip()
                    if not name:
                        continue
                    g = lambda c: "" if pd.isna(r.get(c)) else str(r.get(c)).strip()
                    cond = g("病名") or (conds[0] if len(conds) == 1 else "")
                    recs.append({"日付": ds, "受診者": person, "薬名": name, "種別": g("種別"), "数量": g("数量"),
                                 "日数": 0 if pd.isna(r.get("日数")) else int(r.get("日数")), "用法": g("用法"),
                                 "処方元": hosp.strip(), "登録日時": now, "病名": cond})
                if recs:
                    append_rx(recs)
                    n_rx = len(recs)
            msg = "登録しました。" + (f"処方の薬 {n_rx} 件も記録しました。" if n_rx else "")
            ym = d_in.strftime("%Y-%m")
            result, err = sync_kakeibo(ym)
            if result:
                msg += f"家計簿の{ym}の医療費を{result}しました。"
            if err:
                msg += " ⚠️ " + err
            if dup:
                msg += " ⚠️ 同じ日付・医療機関・金額の記録がすでにありました。重複でないか確認画面で見てください。"
            st.session_state["flash_manual"] = msg
            st.session_state["manual_ver"] = ver + 1
            st.rerun()


def render_family_admin(family):
    with st.expander("👨‍👩‍👧 家族の管理・受診者名の統一"):
        st.write("登録できる家族：" + "、".join(family))
        c1, c2 = st.columns([3, 1])
        new = c1.text_input("家族を追加する（名前）", key="fam_new", label_visibility="collapsed", placeholder="追加する名前")
        if c2.button("追加", key="fam_add"):
            n = new.strip()
            if not n:
                st.warning("名前を入力してください。")
            elif n in family:
                st.info("すでに登録されています。")
            else:
                add_member(n)
                st.session_state["flash_fam"] = f"{n} さんを家族に追加しました。"
                st.rerun()
        ff = st.session_state.pop("flash_fam", None)
        if ff:
            st.success(ff)

        names = set(load_data()["受診者"]) | set(load_rx()["受診者"])
        unknown = sorted(n for n in names if n and n not in family)
        if unknown:
            st.markdown("**家族の一覧にない受診者名が、記録にあります。** 同じ人なら、家族の名前に統一できます。")
            mapping = {}
            for n in unknown:
                to = st.selectbox(f"「{n}」を", ["（そのまま）"] + family, key=f"map_{n}")
                if to != "（そのまま）":
                    mapping[n] = to
            if mapping and st.button("統一する", key="fam_rename"):
                rename_people(mapping)
                st.session_state["flash_fam"] = "受診者名を統一しました。"
                st.rerun()


# ==========================================
# 画面2：確認
# ==========================================
def render_review(family):
    df_all = load_data()
    rx_all = load_rx()
    people = family + sorted(n for n in set(df_all["受診者"]) | set(rx_all["受診者"]) if n and n not in family)
    who = st.selectbox("👤 受診者を選ぶ", ["すべて"] + people, key="rv_who")
    if who != "すべて" and who not in family:
        st.warning("この名前は家族の一覧にありません。「登録」画面の「家族の管理」で統一できます。")

    df = df_all if who == "すべて" else df_all[df_all["受診者"] == who]
    rx = rx_all if who == "すべて" else rx_all[rx_all["受診者"] == who]
    if df.empty and rx.empty:
        st.info("まだ記録がありません。")
        return

    df = df.copy()
    df["年月"] = df["日付"].dt.strftime("%Y-%m")
    years = sorted({y[:4] for y in df["年月"]} | {d.strftime("%Y") for d in rx["日付"]}, reverse=True)
    year = st.selectbox("年", years, key="rv_year")
    dy = df[df["年月"].str.startswith(year)]
    ry = rx[rx["日付"].dt.strftime("%Y") == year]

    m1, m2 = st.columns(2)
    m1.metric(f"{year}年の医療費合計", f"{int(dy['金額'].sum()):,} 円")
    m2.metric("受診・調剤の回数", f"{len(dy)} 回")

    st.markdown("**月ごとの医療費**")
    monthly = dy.groupby(dy["日付"].dt.month)["金額"].sum().reindex(range(1, 13), fill_value=0)
    monthly.index = [f"{m:02d}月" for m in monthly.index]
    st.bar_chart(monthly)

    if who == "すべて":
        st.markdown("**受診者別の合計**")
        st.dataframe(dy.groupby("受診者")["金額"].agg(合計金額="sum", 回数="size"))
    st.markdown("**医療機関別の合計**")
    st.dataframe(dy[dy["医療機関"] != ""].groupby("医療機関")["金額"].agg(合計金額="sum", 回数="size")
                 .sort_values("合計金額", ascending=False))

    st.divider()
    st.subheader("🗂️ 受診・調剤の履歴")
    table_with_detail(dy.sort_values("日付", ascending=False),
                      ["日付", "受診者", "区分", "医療機関", "金額", "病名", "メモ"], "tbl_visits")

    st.divider()
    st.subheader("💊 処方・投薬")
    if rx.empty:
        st.caption("処方の記録はまだありません。")
    else:
        rv = rx.copy()
        rv["終了予定"] = rv["日付"] + pd.to_timedelta(rv["日数"], unit="D")
        st.markdown("**いま服用中と思われる薬**（処方日＋日数が今日以降のもの）")
        cur = rv[(rv["日数"] > 0) & (rv["終了予定"] >= pd.Timestamp(datetime.date.today()))].sort_values("終了予定")
        if cur.empty:
            st.caption("該当する薬はありません（日数が入っている薬だけが対象です）。")
        else:
            table_with_detail(cur, ["受診者", "薬名", "数量", "日数", "用法", "病名", "日付", "終了予定"], "tbl_cur")
        st.markdown("**薬ごとの処方履歴**")
        pick = st.selectbox("薬を選ぶ", ["（すべて）"] + sorted({n for n in rv["薬名"] if n}), key="rx_pick")
        hist = rv if pick == "（すべて）" else rv[rv["薬名"] == pick]
        table_with_detail(hist.sort_values("日付", ascending=False),
                          ["日付", "受診者", "薬名", "数量", "日数", "用法", "病名", "処方元"], "tbl_hist")
        st.caption("※ 薬の名前や量は、読み取りの誤りがありえます。原本（調剤明細書・お薬手帳）を正としてください。")

    conds_all = set()
    for v in list(df["病名"]) + list(rx["病名"]):
        conds_all.update(split_conds(v))
    if conds_all:
        st.markdown("**病名ごとの記録**")
        cpick = st.selectbox("病名を選ぶ", sorted(conds_all), key="rv_cond")
        has = lambda v: cpick in split_conds(v)
        st.caption("受診・調剤の記録")
        table_with_detail(df[df["病名"].apply(has)].sort_values("日付", ascending=False),
                          ["日付", "受診者", "区分", "医療機関", "メモ"], "tbl_cond_v")
        st.caption("この病名で処方された薬")
        table_with_detail(rx[rx["病名"].apply(has)].sort_values("日付", ascending=False),
                          ["日付", "受診者", "薬名", "数量", "日数", "用法"], "tbl_cond_d")

    st.divider()
    with st.expander(f"✏️ {year}年・{who} の記録を修正・削除する"):
        st.caption("値はダブルクリックで直せます。削除は「削除」列にチェックを入れて保存してください。")
        fh = st.session_state.pop("flash_edit", None)
        if fh:
            st.success(fh)
        ever = st.session_state.get("med_editor_ver", 0)
        view = dy[HEADERS].copy()
        view["日付"] = view["日付"].dt.strftime("%Y-%m-%d")
        view.insert(0, "削除", False)
        edited = st.data_editor(
            view, num_rows="fixed", key=f"med_editor_{who}_{year}_{ever}",
            column_config={"支払方法": st.column_config.SelectboxColumn(options=PAY_METHODS),
                           "登録日時": st.column_config.TextColumn(disabled=True)},
        )
        if st.button("受診・調剤の変更を保存する", type="primary", key="med_save"):
            keep = normalize(edited[~edited["削除"].fillna(False).astype(bool)].drop(columns="削除"))
            fresh = read_fresh()
            hit = fresh["日付"].dt.strftime("%Y").eq(year)
            if who != "すべて":
                hit &= fresh["受診者"].eq(who)
            touched = set(fresh.loc[hit, "日付"].dt.strftime("%Y-%m")) | set(keep["日付"].dt.strftime("%Y-%m"))
            write_all(pd.concat([fresh[~hit], keep], ignore_index=True))
            errs = [e for ym in sorted(touched) for _, e in [sync_kakeibo(ym)] if e]
            st.session_state["med_editor_ver"] = ever + 1
            st.session_state["flash_edit"] = "更新しました。" + (" ⚠️ " + errs[0] if errs else "")
            st.rerun()

        if not ry.empty:
            st.markdown("**処方の記録**")
            rview = ry.copy()
            rview["日付"] = rview["日付"].dt.strftime("%Y-%m-%d")
            rview.insert(0, "削除", False)
            edited_rx = st.data_editor(
                rview, num_rows="fixed", key=f"rx_editor_{who}_{year}_{ever}",
                column_config={"種別": st.column_config.SelectboxColumn(options=RX_KINDS),
                               "登録日時": st.column_config.TextColumn(disabled=True)},
            )
            if st.button("処方の変更を保存する", key="rx_save"):
                keep_rx = normalize_rx(edited_rx[~edited_rx["削除"].fillna(False).astype(bool)].drop(columns="削除"))
                fresh_rx = read_rx_fresh()
                hit = fresh_rx["日付"].dt.strftime("%Y").eq(year)
                if who != "すべて":
                    hit &= fresh_rx["受診者"].eq(who)
                write_rx_all(pd.concat([fresh_rx[~hit], keep_rx], ignore_index=True))
                st.session_state["med_editor_ver"] = ever + 1
                st.session_state["flash_edit"] = "処方の記録を更新しました。"
                st.rerun()

    with st.expander("🔁 月の合計を家計簿へ反映し直す"):
        months = sorted(set(df_all["日付"].dt.strftime("%Y-%m")), reverse=True)
        if months:
            sel = st.selectbox("月", months, key="resync_month")
            if st.button("反映し直す", key="med_resync"):
                result, err = sync_kakeibo(sel)
                if err:
                    st.warning(err)
                elif result:
                    st.success(f"家計簿の{sel}の医療費を{result}しました（家族全員の合計です）。")
                else:
                    st.info("家計簿への連携設定（KAKEIBO_SPREADSHEET_ID）がないため、反映していません。")


# ==========================================
# 画面
# ==========================================
st.title("🏥 医療費アプリ")

if not check_password():
    st.stop()

st.caption("💾 保存先：" + ("医療費専用のGoogleスプレッドシート" if use_sheets()
                         else "このアプリ内のCSV（テスト用。公開環境では再起動で消えます）"))

family = load_family()
screen_reg, screen_rev = st.tabs(["📝 登録", "🔍 確認"])

with screen_reg:
    t_inbox, t_manual = st.tabs(["📥 受付箱から取り込む", "✏️ 手入力"])
    with t_inbox:
        render_inbox_tab(
            find_dates=find_dates, find_amounts=find_amounts, find_hospital=find_hospital,
            guess_kind=guess_kind, find_drugs=find_drugs,
            load_data=load_data, load_rx=load_rx,
            append_row=append_row, append_rx=append_rx, sync_kakeibo=sync_kakeibo,
            kind_options=KIND_OPTIONS, pay_methods=PAY_METHODS, rx_kinds=RX_KINDS,
            people=family,
        )
    with t_manual:
        render_manual(family)
    render_family_admin(family)

with screen_rev:
    render_review(family)
