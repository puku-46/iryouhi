"""医療費アプリの「📥 受付箱」タブ。

OCR受付アプリで「医療費」宛てに送られた書類（領収証・調剤明細書など）の文字を、
内容を確認しながら医療費アプリに登録します。登録（または破棄）すると、受付箱の読み取り文字は消えます。
読み取りと入力の項目は、「📷 読み取り・登録」タブと同じです（解析の関数も同じものを使います）。

medical_app.py からは、次の1か所を呼ぶだけです。

    from inbox_tab_medical import render_inbox_tab
    ...
    with tab4:
        render_inbox_tab(
            find_dates=find_dates, find_amounts=find_amounts, find_hospital=find_hospital,
            guess_kind=guess_kind, find_drugs=find_drugs,
            load_data=load_data, load_rx=load_rx,
            append_row=append_row, append_rx=append_rx, sync_kakeibo=sync_kakeibo,
            kind_options=KIND_OPTIONS, pay_methods=PAY_METHODS, rx_kinds=RX_KINDS,
        )

Secrets に必要なもの（今ある [gspread] の json_secrets をそのまま使います）:
    INBOX_SHEET_ID = "受付箱のスプレッドシートのID"     ← [gspread] より上に書く
"""
import datetime
import json
import re

import pandas as pd
import streamlit as st

from drug_parse import find_drugs_table
from inbox import list_pending, mark_discarded, mark_imported

DEST = "医療費"            # 受付箱の「宛先」


def _enabled():
    try:
        return "gspread" in st.secrets and "INBOX_SHEET_ID" in st.secrets
    except Exception:
        return False


def _creds():
    return json.loads(st.secrets["gspread"]["json_secrets"], strict=False)


@st.cache_data(ttl=60, show_spinner=False)
def _load_pending():
    """未処理の受付を、新しい順で返す（60秒キャッシュ。登録・破棄のたびに消える）"""
    return list_pending(_creds(), st.secrets["INBOX_SHEET_ID"], DEST)


def _undouble(text):
    """文字が二重になった文章（令令和和 88 年年 66 月月 1616 日日）を、1つずつに戻す。
    日付を探す最後の手段にだけ使う（「1,000」が「1,00」になるなど、ほかの用途には向きません）。"""
    t = re.sub(r"(\d{1,2})\1(?!\d)", r"\1", text)
    return re.sub(r"([^\d\s])\1", r"\1", t)


def _dates(find_dates, texts):
    out = []
    for t in texts:
        out += find_dates(t)
    if not out:                                  # 見つからないとき：二重になった日付かもしれない
        for t in texts:
            out += find_dates(_undouble(t))
    return out


def render_inbox_tab(*, find_dates, find_amounts, find_hospital, guess_kind, find_drugs,
                     load_data, load_rx, append_row, append_rx, sync_kakeibo,
                     kind_options, pay_methods, rx_kinds):
    st.header("受付箱から取り込む")
    st.caption(
        "OCR受付アプリで「医療費」宛てに送った書類を、内容を確認して登録します。"
        "登録（または破棄）すると、受付箱に残っていた読み取り文字は消えます。"
    )

    if not _enabled():
        st.info("受付箱の設定がありません。Secrets に INBOX_SHEET_ID を追加してください。")
        return

    flash = st.session_state.pop("inbox_flash", None)
    if flash:
        st.success(flash)

    if st.button("🔄 最新の状態にする", key="inbox_refresh"):
        st.cache_data.clear()
        st.rerun()

    try:
        items = _load_pending()
    except Exception as e:
        st.error(f"受付箱を読み込めませんでした：{type(e).__name__}：{str(e)[:100]}")
        return
    if not items:
        st.info("未処理の受付はありません。")
        return

    labels = {f"{it['受付日時']}　（ID：{it['ID']}）": it for it in items}
    st.write(f"未処理：{len(items)}件")
    it = labels[st.selectbox("取り込む受付を選ぶ（新しい順）", list(labels))]
    iid = it["ID"]
    k = f"mib_{iid}_"

    # 読み取り順の文字（薬の行の解析に向く）と、行を組み直した文字（日付の解析に向く）の両方を使う
    text_raw = it.get("本文(読取順)", "") or ""
    text_lines = it.get("本文", "") or ""
    text = text_raw or text_lines
    texts = [t for t in (text_lines, text_raw) if t]

    today = datetime.date.today()
    dates = _dates(find_dates, texts)
    amounts = []
    for t in (text_raw, text_lines):
        for a in find_amounts(t):
            if a not in amounts:
                amounts.append(a)
    amounts = amounts[:8]
    hospital = find_hospital(text_raw) or find_hospital(text_lines)
    kind = guess_kind(text_raw + "\n" + text_lines)
    drugs, usage_hints = [], []
    if kind == "調剤":
        drugs = find_drugs(text_raw) or find_drugs(text_lines)        # 従来の形（「1 内服 薬名」）
        if not drugs:                                                   # 表の形の調剤明細書
            drugs, usage_hints = find_drugs_table(text_raw, text_lines)

    with st.expander("📄 読み取った文字（確認用）"):
        st.text(text if text.strip() else "（文字を読み取れませんでした）")
    if text_lines and text_lines != text_raw:
        with st.expander("📄 行を組み直した文字（確認用）"):
            st.text(text_lines)
    st.caption("↓ 読み取り結果から自動で入れた内容です。書類と見比べて、違っていたら直してから登録してください。")

    # --- 入力（「📷 読み取り・登録」タブと同じ項目） ---
    df_med = load_data()
    past_people = sorted({p for p in df_med["受診者"] if p})

    d_in = st.date_input("診療日・調剤日", next((d for d in dates if d <= today), today), key=k + "d")
    pc1, pc2 = st.columns(2)
    with pc1:
        picked_person = st.selectbox("受診者", [""] + past_people, key=k + "pp")
    with pc2:
        new_person = st.text_input("受診者（新しい人はこちらに入力）", key=k + "np")
    kind_sel = st.radio("区分", kind_options, index=kind_options.index(kind), horizontal=True, key=k + "k")
    hosp = st.text_input("医療機関（受診先・処方元）", value=hospital, key=k + "h")
    amt = st.number_input(
        "窓口で支払った金額（円）", min_value=0, step=10,
        value=int(amounts[0]) if amounts else 0, key=k + "a",
    )
    if len(amounts) > 1:
        st.caption("他の金額の候補： " + " / ".join(f"{a:,}円" for a in amounts[1:]))
    pay = st.radio("支払方法", pay_methods, horizontal=True, key=k + "pay")

    past_conds = set()
    for v in df_med["病名"]:
        past_conds.update(x.strip() for x in re.split(r"[、,・]", v) if x.strip())
    for v in load_rx()["病名"]:
        past_conds.update(x.strip() for x in re.split(r"[、,・]", v) if x.strip())
    cond_pick = st.multiselect("病名・受診の理由（過去に入力したものから選べます）", sorted(past_conds), key=k + "cp")
    cond_new = st.text_input(
        "病名・受診の理由（新しいものはこちらに入力。複数あるときは「、」で区切る）", key=k + "cn"
    )
    conds = list(dict.fromkeys(cond_pick + [x.strip() for x in re.split(r"[、,]", cond_new) if x.strip()]))
    memo = st.text_input("症状・体調などのメモ（任意）", key=k + "m")

    rx_df = None
    if kind_sel == "調剤":
        st.markdown("**💊 処方された薬**（読み取り結果です。薬の名前や量は、原本と見比べて、必ず確認してください）")
        cols = ["薬名", "種別", "数量", "日数", "用法", "病名"]
        base = pd.DataFrame(drugs, columns=cols[:5])
        base["日数"] = pd.to_numeric(base["日数"], errors="coerce").fillna(0).astype(int)
        base["病名"] = ""
        rx_df = st.data_editor(
            base[cols],
            num_rows="dynamic",
            column_config={
                "種別": st.column_config.SelectboxColumn(options=rx_kinds),
                "日数": st.column_config.NumberColumn(min_value=0, step=1, format="%d"),
                "病名": st.column_config.SelectboxColumn(options=conds) if conds else st.column_config.TextColumn(),
            },
            hide_index=True,
            key=k + "rx",
        )
        st.caption("病名の欄が空の薬には、病名が1つだけのとき、その病名を自動で入れて登録します。")
        if usage_hints:
            st.caption(
                "明細に出ている服用のタイミング： " + " ／ ".join(usage_hints)
                + "（どの薬のものかは、表の形では読み取れません。原本を見て、「用法」の欄に入れてください）"
            )
        if not drugs:
            st.caption("薬の名前が読み取れませんでした。調剤明細書も送るか、上の表に直接入力してください（行は表の下の＋で増やせます）。")

    rx_only = False
    if kind_sel == "調剤":
        rx_only = st.checkbox(
            "薬の記録だけ登録する（金額は、別の領収証で登録するとき。二重に計上しないためのものです）",
            value=bool(drugs),                 # 薬が読み取れた（＝調剤明細書）ときは、初めからオン。支払いも同じ書類なら、外してください
            key=k + "rxonly",
        )

    # --- 登録 ---
    if st.button("登録する", type="primary", key=k + "save"):
        person = new_person.strip() or picked_person
        has_rx = rx_df is not None and bool(rx_df["薬名"].fillna("").astype(str).str.strip().any())
        if not person:
            st.warning("受診者を選ぶか入力してください。")
        elif rx_only and not has_rx:
            st.warning("登録する薬がありません。薬の表に、薬の名前を入れてください。")
        elif not rx_only and amt == 0:
            st.warning("金額が0円です。金額を入力してください。")
        else:
            dup = False
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if not rx_only:
                dup = bool(
                    (
                        (df_med["日付"] == pd.Timestamp(d_in))
                        & (df_med["医療機関"] == hosp.strip())
                        & (df_med["金額"] == int(amt))
                    ).any()
                )
                append_row({
                    "日付": d_in.strftime("%Y-%m-%d"),
                    "受診者": person,
                    "医療機関": hosp.strip(),
                    "金額": int(amt),
                    "支払方法": pay,
                    "病名": "、".join(conds),
                    "メモ": memo.strip(),
                    "登録日時": now,
                    "区分": kind_sel,
                })
            n_rx = 0
            if kind_sel == "調剤" and rx_df is not None:
                recs = []
                for _, r in rx_df.iterrows():
                    name = "" if pd.isna(r.get("薬名")) else str(r.get("薬名")).strip()
                    if not name:
                        continue
                    cond = "" if pd.isna(r.get("病名")) else str(r.get("病名")).strip()
                    if not cond and len(conds) == 1:
                        cond = conds[0]
                    recs.append({
                        "日付": d_in.strftime("%Y-%m-%d"),
                        "受診者": person,
                        "薬名": name,
                        "種別": "" if pd.isna(r.get("種別")) else str(r.get("種別")),
                        "数量": "" if pd.isna(r.get("数量")) else str(r.get("数量")).strip(),
                        "日数": 0 if pd.isna(r.get("日数")) else int(r.get("日数")),
                        "用法": "" if pd.isna(r.get("用法")) else str(r.get("用法")).strip(),
                        "処方元": hosp.strip(),
                        "登録日時": now,
                        "病名": cond,
                    })
                if recs:
                    append_rx(recs)
                    n_rx = len(recs)
            msg = "登録しました。" if not rx_only else "薬の記録だけ登録しました（金額は登録していません）。"
            if n_rx:
                msg += f"処方の薬 {n_rx} 件も記録しました。" if not rx_only else f"処方の薬 {n_rx} 件を記録しました。"
            if not rx_only:
                ym = d_in.strftime("%Y-%m")
                result, err = sync_kakeibo(ym)
                if result:
                    msg += f"家計簿の{ym}の医療費を{result}しました。"
                if err:
                    msg += " ⚠️ " + err
            try:
                mark_imported(_creds(), st.secrets["INBOX_SHEET_ID"], iid, clear_text=True)
                msg += " 受付箱の読み取り文字は消しました。"
            except Exception as e:
                msg += (
                    f" ⚠️ 受付箱の状態を「取込済」にできませんでした（{type(e).__name__}）。"
                    "二重登録に注意し、受付箱のスプレッドシートで本文を消してください。"
                )
            if dup:
                msg += " ⚠️ 同じ日付・医療機関・金額の記録がすでにありました。重複でないか履歴で確認してください。"
            st.session_state["inbox_flash"] = msg
            st.cache_data.clear()
            st.rerun()

    # --- 破棄 ---
    if st.button("🗑️ この受付を破棄する（取り込まない）", key=k + "drop"):
        try:
            mark_discarded(_creds(), st.secrets["INBOX_SHEET_ID"], iid, clear_text=True)
            st.session_state["inbox_flash"] = f"受付（ID：{iid}）を破棄し、読み取り文字を消しました。"
            st.cache_data.clear()
            st.rerun()
        except Exception as e:
            st.error(f"破棄できませんでした：{type(e).__name__}：{str(e)[:100]}")
